"""Stage a first portable install from already-admitted exact release artifacts."""
import argparse
import hashlib
import json
import re
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent),str(HERE.parent.parent/'assertion-memory-visual')]
from base_payload import SPEC as BASE_SPEC, validate as validate_base
from release_core import unpack
from runtime_companion import verify as verify_runtime
from visual_policy import archive_spec, validate as validate_visual

PYTHON = sys.executable
LOCK_LINE = re.compile(r'[A-Za-z0-9_.-]+==[A-Za-z0-9_.+!-]+(?: --hash=sha256:[a-f0-9]{64})+')
BUILD_ENV = {'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','PYTHONDONTWRITEBYTECODE':'1'}


def install_new(root, *, base_archive, base_revision, base_sha, visual_archive, visual_runtime,
                visual_expected, runtime_sha, lane, wheelhouse, requirements, requirements_sha, base_tag=None):
    """Offline only. Caller owns exact authorized metadata, lock and persistent mounts.

    This first-install operation refuses an existing target, never alters a
    preexisting database, and never calls either installed remote receiver.
    """
    root=Path(root)
    if not root.is_absolute() or root.parent.resolve(strict=True)!=root.parent or os.path.lexists(root):
        raise ValueError('fresh disposable installation root required')
    lock=Path(requirements).resolve(strict=True)
    raw_lock=lock.read_bytes()
    if len(raw_lock)>65_536 or hashlib.sha256(raw_lock).hexdigest()!=requirements_sha:
        raise ValueError('offline wheel lock differs from admitted digest')
    rows=raw_lock.decode('ascii').splitlines()
    if not rows or not all(LOCK_LINE.fullmatch(row) for row in rows):
        raise ValueError('offline lock may only contain pinned package versions and hashes')
    local_wheels=Path(wheelhouse).resolve(strict=True)
    if not local_wheels.is_dir() or any(x.is_symlink() or not x.is_file() or x.suffix!='.whl'
                                     for x in local_wheels.iterdir()):
        raise ValueError('wheelhouse must contain only ordinary local wheels')
    with TemporaryDirectory(prefix='.portable-build-',dir=root.parent) as tmp:
        work=Path(tmp)
        image=work/'image'
        image.mkdir(mode=0o700)
        (work/'base-unpack').mkdir()
        (work/'visual-unpack').mkdir()
        with Path(base_archive).open('rb') as src:
            base=unpack(src,work/'base-unpack',base_sha,BASE_SPEC)
        validate_base(base,base_revision,base_sha)
        if base_tag is not None and (base/'BASE_RELEASE_TAG').read_bytes() != (base_tag+'\n').encode('ascii'):
            raise ValueError('Base tag differs from protected release')
        if not (base/'prototypes/assertion_memory/portable_runtime.py').is_file():
            raise ValueError('Base archive lacks portable entrypoint')
        base.rename(image/'base')
        with Path(visual_archive).open('rb') as src:
            assets=unpack(src,work/'visual-unpack',visual_expected['static_sha'],archive_spec())
        digest=validate_visual(assets)
        visual=image/'visual'
        (visual/'releases').mkdir(parents=True)
        assets.rename(visual/'releases'/digest)
        (visual/'current').symlink_to('releases/'+digest)
        with Path(visual_runtime).open('rb') as src:
            raw=src.read(1_048_577)
        if len(raw)>1_048_576:
            raise ValueError('oversized Visual companion')
        files=verify_runtime(raw, visual_expected, runtime_sha, stage=lane)
        for name,data in files.items():
            (visual/name).write_bytes(data)
        # No untrusted install script, network or existing task environment.
        verified_requirements=work/'requirements.lock'
        verified_requirements.write_bytes(raw_lock)
        venv=image/'base'/'venv'
        subprocess.run([PYTHON,'-m','venv',str(venv)],check=True,env=BUILD_ENV)
        subprocess.run([str(venv/'bin/python'),'-m','pip','--isolated','install','--no-index',
                        '--require-hashes','--no-deps','--only-binary=:all:','--find-links',str(local_wheels),
                        '-r',str(verified_requirements)],check=True,env=BUILD_ENV)
        subprocess.run([str(venv/'bin/python'),'-m','pip','--isolated','check'],check=True,env=BUILD_ENV)
        if os.path.lexists(root):
            raise ValueError('installation target appeared during preparation')
        image.rename(root)
    return root/'base',root/'visual'

if __name__=='__main__':
    from launch_pair import serve
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',required=True,type=Path)
    for name in ('base-archive','visual-archive','visual-runtime','wheelhouse','requirements'):
        parser.add_argument('--'+name,required=True,type=Path)
    for name in ('base-revision','base-sha','runtime-sha','requirements-sha'):
        parser.add_argument('--'+name,required=True)
    parser.add_argument('--visual-expected',required=True,type=Path)
    parser.add_argument('--lane',required=True,choices=('test','prod'))
    parser.add_argument('--base-browser-port',required=True,type=int)
    parser.add_argument('--visual-port',required=True,type=int)
    args=vars(parser.parse_args())
    base_port,visual_port=(args.pop(k) for k in ('base_browser_port','visual_port'))
    args['visual_expected']=json.loads(args['visual_expected'].read_bytes())
    base,visual=install_new(**args)
    os.environ['MEMORY_VISUAL_STATE_ROOT']=str(visual)
    serve(base,visual,base_port,visual_port)
