"""Base archive policy shared by both scopes; no authorization decisions here."""
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import stat
import tempfile

from release_core import ArchiveSpec, RELEASE_NAME, current_target, deploy as common_deploy, swap, unpack
from release_retention import BASE_NAME, Store, bindings


def permitted(item, path):
    return not any((part.startswith('.') and part!='.gitignore')
        or part.endswith(('.db','.sqlite','.sqlite3','.pem','.key','.db-wal','.sqlite3-wal','.env'))
        or part in {'__pycache__','node_modules','secrets'} for part in path.parts)


SPEC=ArchiveSpec('r|gz',96*1024**2,350*1024**2,20_000,permitted,True)


def read_manifest(payload):
    manifest=payload/'SHA256SUMS'
    if not manifest.is_file() or manifest.stat().st_size>5*1024**2: raise ValueError('missing_manifest')
    expected={}
    for line in manifest.read_text().splitlines():
        digest,sep,location=line.partition('  ')
        path=PurePosixPath(location)
        if (not sep or not re.fullmatch('[a-f0-9]{64}',digest) or path.is_absolute()
                or '..' in path.parts or not path.parts or path in expected):
            raise ValueError('manifest_invalid')
        expected[path]=digest
    return expected


def verify_manifest(payload):
    manifest=payload/'SHA256SUMS'
    expected=read_manifest(payload)
    actual={PurePosixPath(path.relative_to(payload)) for path in payload.rglob('*')
            if path!=manifest and path.is_file()}
    if actual!=expected.keys(): raise ValueError('manifest_membership')
    for name,digest in expected.items():
        with (payload/name).open('rb') as stream:
            if not hmac.compare_digest(hashlib.file_digest(stream,'sha256').hexdigest(),digest):
                raise ValueError('manifest_digest')

def run_hook(script,action,location,*,lock_fd):
    result=subprocess.run(['/bin/bash',str(script),action,str(location)],
        cwd=location,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':os.environ['HOME'],
          'XDG_RUNTIME_DIR':f'/run/user/{os.getuid()}','LANG':'C.UTF-8'},pass_fds=(lock_fd,),timeout=300)
    if result.returncode!=0: raise RuntimeError(action)

def validate(staged, revision, digest):
    standard=staged/'prototypes/assertion_memory/http_server.py'
    app=staged if standard.is_file() else staged/'source'
    if not (app/'prototypes/assertion_memory/http_server.py').is_file():
        raise ValueError('source_layout')
    if not (app/'apps/graph_viewer/web/dist/index.html').is_file():
        raise ValueError('compiled_viewer_missing')
    if (staged/'REVISION').read_text().strip()!=revision:
        raise ValueError('revision_mismatch')
    if (staged/'QA_PROFILE').read_text().strip()!='assertion-memory-synthetic-qa-v1':
        raise ValueError('release_profile')
    verify_manifest(staged)
    return f'{revision}-{digest}'


def validate_retained(incoming,release):
    """Recheck original immutable manifest paths; only the prepared venv is mutable."""
    manifest=incoming/'SHA256SUMS'
    baseline=read_manifest(incoming)
    expected=set(baseline)|{PurePosixPath('SHA256SUMS')}
    expected_dirs={d for name in expected for d in name.parents}
    seen=set()
    for directory,dirs,files in os.walk(release,followlinks=False):
        here=Path(directory)
        relative=here.relative_to(release)
        if not relative.parts and 'venv' in dirs:
            # The venv is produced by the independently owned service hook,
            # not part of the raw artifact. Never permit a venv-root symlink.
            if (here/'venv').is_symlink() or PurePosixPath('venv') in expected:
                raise ValueError('retained_release_changed')
            dirs.remove('venv')
        for name in dirs:
            path=here/name
            relative_path=PurePosixPath(path.relative_to(release))
            if path.is_symlink() or relative_path not in expected_dirs:
                # Empty immutable directories are harmless but a directory not
                # in the original archive cannot shadow an expected module.
                if path.is_symlink() or not (incoming/relative_path).is_dir():
                    raise ValueError('retained_release_changed')
        for name in files:
            path=here/name
            relative_path=PurePosixPath(path.relative_to(release))
            if relative_path==PurePosixPath('.prepared-v1'):
                continue
            if relative_path not in expected or path.is_symlink():
                raise ValueError('retained_release_changed')
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,'rb') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError('retained_release_changed')
                if relative_path==PurePosixPath('SHA256SUMS'):
                    if stream.read(manifest.stat().st_size+1)!=manifest.read_bytes():
                        raise ValueError('retained_release_changed')
                elif not hmac.compare_digest(hashlib.file_digest(stream,'sha256').hexdigest(),baseline[relative_path]):
                    raise ValueError('retained_release_changed')
            seen.add(relative_path)
    if seen!=expected:
        raise ValueError('retained_release_changed')


def retention_candidate(path):
    """Recognize only manifest-validated Base artifacts and their generated venv.

    No legacy filename, only-matching-directory-name or malformed partial
    artifact qualifies. A failed venv prepare retains the raw verified manifest.
    """
    if not BASE_NAME.fullmatch(path.name):
        raise ValueError('retention_invalid_base_name')
    revision=path.name.split('-',1)[0]
    if (path/'REVISION').is_symlink() or (path/'REVISION').stat().st_size!=41:
        raise ValueError('retention_invalid_base_revision')
    if (path/'REVISION').read_bytes()!=revision.encode()+b'\n':
        raise ValueError('retention_invalid_base_revision')
    tag=path/'BASE_RELEASE_TAG'
    if (tag.is_symlink() or not tag.is_file() or tag.stat().st_size>128 or
            not re.fullmatch(rb'assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?\n',tag.read_bytes())):
        raise ValueError('retention_invalid_base_tag')
    if (path/'SHA256SUMS').is_symlink():
        raise ValueError('retention_invalid_base_manifest')
    validate_retained(path,path)


def simple_launcher(config):
    path=Path(config)/'simple-base-launch.json'
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        parent=path.parent.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022
                or info.st_nlink!=1 or not os.path.samestat(info,path.lstat())
                or not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=0 or parent.st_mode&0o022
                or path.resolve(strict=True)!=path):
            raise ValueError('untrusted Base launcher configuration')
        raw=stream.read(8193)
    if len(raw)>8192:
        raise ValueError('oversized Base launcher configuration')
    document=json.loads(raw)
    command=document.get('supervisor') if type(document) is dict and document.keys()=={'supervisor'} else None
    if (type(command) is not list or not command or not all(type(x) is str and x for x in command)
            or not Path(command[0]).is_absolute()):
        raise ValueError('invalid managed Base supervisor command')
    return command


def protect_removal(path):
    # Scope guard only, not a product readiness test. Do not traverse a
    # bind mount or an unknown payload sitting in a digest-shaped directory.
    for line in Path('/proc/self/mountinfo').read_bytes().splitlines():
        mount=re.sub(rb'\\([0-7]{3})',lambda m:bytes((int(m[1],8),)),line.split()[4])
        if Path(os.fsdecode(mount)).is_relative_to(path):
            raise ValueError('mounted content is not a managed Base application file')
    if any(not permitted(None, member) for member in read_manifest(path)):
        raise ValueError('non-application Base release file')
    retention_candidate(path)


def replace_release(stream, revision, digest, *, root, command):
    root=Path(root)
    if not root.is_absolute() or root.resolve(strict=True)!=root:
        raise ValueError('untrusted Base release root')
    releases=root/'releases'
    if not releases.is_dir() or releases.resolve(strict=True)!=releases:
        raise ValueError('untrusted managed Base release directory')
    with os.fdopen(os.open(root/'deploy.lock',os.O_RDWR|os.O_NOFOLLOW),'rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(prefix='.incoming-',dir=root) as temp:
            staged=unpack(stream,Path(temp),digest,SPEC)
            release=validate(staged,revision,digest)
            target=releases/release
            previous=current_target(root)
            paths={target} if previous is None else {target,Path(previous)}
            for item in paths:
                if (item.parent!=releases or not RELEASE_NAME.fullmatch(item.name)
                        or item.is_symlink() or item.exists() and not item.is_dir()):
                    raise ValueError('untrusted managed Base application directory')
            for item in paths:
                if item.exists():
                    protect_removal(item)
            for item in paths:
                if item.exists():
                    shutil.rmtree(item)
            shutil.copytree(staged,target)
            swap(root,target)
            # Wait for the existing supervisor command to acknowledge handoff,
            # never for the Base service to exit.
            subprocess.run(command,cwd=target,check=True,timeout=30,
                           env=os.environ|{'PYTHONDONTWRITEBYTECODE':'1'})
    return release


def deploy(stream, revision, digest, *, root, config, hook=None):
    if not re.fullmatch(r'[0-9a-f]{40}',revision):
        raise ValueError('invalid_release_revision')
    command=simple_launcher(config)
    if command is not None:
        return replace_release(stream,revision,digest,root=root,command=command)
    checked_hook=Path(config)/'service-hook.sh'
    if hook is not None:
        factory=None
    else:
        data=checked_hook.lstat()
        if not stat.S_ISREG(data.st_mode) or data.st_uid!=0 or data.st_mode&0o022:
            raise ValueError('untrusted_hook')
        def factory(fd):
            return lambda action,release: run_hook(checked_hook,action,release,lock_fd=fd)
    retention=bindings(root,(Store('base',retention_candidate),))
    return common_deploy(stream,digest,root=root,spec=SPEC,
        validate=lambda staged:validate(staged,revision,digest),hook=hook,retained=validate_retained,hook_factory=factory,retention_factory=retention)
