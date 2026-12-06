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

from release_core import ArchiveSpec, PENDING, RELEASE_NAME, current_target, deploy as common_deploy, is_prepared, prepare, swap, unpack
from release_retention import BASE_NAME, Store, bindings
import release_retention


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
    if not (app/'prototypes/assertion_memory/browser_api/app.py').is_file():
        raise ValueError('browser_api_missing')
    if not (app/'prototypes/assertion_memory/requirements-browser-api.txt').is_file():
        raise ValueError('browser_api_requirements_missing')
    if (app/'apps').exists() or (app/'tools/assertion-memory-visual').exists():
        raise ValueError('base_frontend_not_allowed')
    if (staged/'REVISION').read_text().strip()!=revision:
        raise ValueError('revision_mismatch')
    if (staged/'QA_PROFILE').read_text().strip()!='assertion-memory-synthetic-qa-v1':
        raise ValueError('release_profile')
    verify_manifest(staged)
    return f'{revision}-{digest}'


def require_native_artifact(staged):
    flag=PurePosixPath('BASE_BROWSER_LISTENER_CONTRACT')
    if (flag not in read_manifest(staged)
            or (staged/flag).read_bytes()!=b'assertion-memory-base-browser-listener-v1\n'):
        raise ValueError('native_base_artifact_required')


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


BASE_CONTROL=Path('/etc/assertion-release')
BASE_LANES={'test':'test','production':'prod'}
_ABSENT=object()


def distinct_launcher_fields(items):
    result=dict(items)
    if len(result)!=len(items):
        raise ValueError('duplicate Base launcher field')
    return result


def read_launcher_document(path):
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return _ABSENT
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
    return json.loads(raw,object_pairs_hook=distinct_launcher_fields)


def checked_launcher_command(command):
    if (type(command) is not list or not command
            or not all(type(x) is str and x and chr(0) not in x for x in command)
            or not Path(command[0]).is_absolute()):
        raise ValueError('invalid managed Base supervisor command')
    try:
        for arg in command:
            arg.encode('utf-8', errors='strict')
    except UnicodeEncodeError:
        raise ValueError('invalid managed Base supervisor command') from None
    return command


def simple_launcher(config):
    config=Path(config)
    lane=BASE_LANES.get(config.name) if config.parent==BASE_CONTROL else None
    if lane is None:
        # Noncanonical callers are unchanged; no production pair access.
        document=read_launcher_document(config/'simple-base-launch.json')
        if document is _ABSENT:
            return None
        return checked_launcher_command(document.get('supervisor')
            if type(document) is dict and document.keys()=={'supervisor'} else None)

    # Canonical lanes never independently opt in. A stale one-lane selector,
    # even a broken symlink, is drift rather than a fallback.
    for name in BASE_LANES:
        try:
            (BASE_CONTROL / name / 'simple-base-launch.json').lstat()
        except FileNotFoundError:
            continue
        raise ValueError('base_release_unpaired_selector')
    document=read_launcher_document(BASE_CONTROL/'simple-base-launch-pair-v1.json')
    if document is _ABSENT:
        return None
    if type(document) is not dict or document.keys()!={'test','prod'}:
        raise ValueError('invalid paired Base launcher configuration')
    commands={name:checked_launcher_command(argv) for name,argv in document.items()}
    if any(base_current_only_present(release_retention.SCOPES['base-'+name][0]) for name in commands):
        raise ValueError('base_release_mode_conflict')
    return commands[lane]


TEST_RELEASE_ROOT = Path('/srv/assertion-release/test')
TEST_GRAPH = 'assertion-test-deploy-graph.service'
TEST_MCP = 'assertion-test-deploy-mcp.service'
TEST_PORTABLE = 'assertion-memory-portable-base.service'
USER_CONTROL = ('/usr/bin/systemctl', '--user')


def handoff_existing_test(root, config, command, previous, *, lock_fd):
    """Release only the fixed split TEST units, under the receiver's lock."""
    if Path(config) != BASE_CONTROL/'test':
        return
    if (root != TEST_RELEASE_ROOT or previous is None
            or command != [*USER_CONTROL, 'restart', TEST_PORTABLE]
            or not os.path.samestat(os.fstat(lock_fd), (root/'deploy.lock').lstat())):
        raise ValueError('simple TEST handoff not bound to the admitted release lane')

    def state(unit):
        result = subprocess.check_output([*USER_CONTROL, 'show', '--no-pager',
            '-p', 'LoadState', '-p', 'ActiveState', '-p', 'MainPID', unit],
            text=True, timeout=10)
        return dict(line.split('=', 1) for line in result.splitlines())

    portable = state(TEST_PORTABLE)
    marker = (Path(config)/'portable-base-commissioned-v1.json').lstat()
    if (not stat.S_ISREG(marker.st_mode) or marker.st_uid != 0 or marker.st_mode & 0o022
            or marker.st_nlink != 1 or portable.get('LoadState') != 'loaded'):
        raise ValueError('simple TEST portable supervisor is not installed')
    units = (TEST_GRAPH, TEST_MCP)
    split = [state(unit) for unit in units]
    split_inactive = all(x.get('ActiveState') == 'inactive' and x.get('MainPID') == '0' for x in split)
    if split_inactive and portable.get('ActiveState') == 'active':
        return  # Already unified; the ordinary supervisor restarts it.
    if not split_inactive and (split[0].get('MainPID') == split[1].get('MainPID')
            or portable.get('ActiveState') != 'inactive' or portable.get('MainPID') != '0'
            or any(x.get('LoadState') != 'loaded' or x.get('ActiveState') != 'active'
                   or not x.get('MainPID','').isdigit() or int(x['MainPID']) <= 1
                   or Path('/proc',x['MainPID'],'cwd').resolve(strict=True) != Path(previous)
                   for x in split)):
        raise ValueError('unexpected split TEST service state')
    if not split_inactive:
        subprocess.run([*USER_CONTROL, 'stop', *units], check=True, timeout=30)
    if any(state(u).get('MainPID') != '0' for u in units):
        raise ValueError('split TEST listener did not stop')
    occupied = subprocess.check_output(['/usr/bin/ss', '-H', '-ltn',
        '( sport = :8891 or sport = :8893 )'], text=True, timeout=5)
    if occupied.strip():
        raise ValueError('existing TEST listener port is still occupied')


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


def base_current_only_present(root):
    for scope in ('base-test','base-prod'):
        if release_retention.SCOPES[scope][0]==Path(root):
            try:
                (release_retention.CONFIG/(scope+'.enabled')).lstat()
            except FileNotFoundError:
                return False
            return True
    return False


def recheck_mode(root, config, selected):
    # Caller holds this lane's ordinary deploy.lock, before any app mutation.
    observed=simple_launcher(config)
    if observed is not None and base_current_only_present(root):
        raise ValueError('base_release_mode_conflict')
    if observed!=selected:
        raise ValueError('base_release_mode_changed')


def replace_release(stream, revision, digest, *, root, config, command, prepare_hook, require_pending_binding=False):
    root=Path(root)
    if not root.is_absolute() or root.resolve(strict=True)!=root:
        raise ValueError('untrusted Base release root')
    releases=root/'releases'
    if not releases.is_dir() or releases.resolve(strict=True)!=releases:
        raise ValueError('untrusted managed Base release directory')
    with os.fdopen(os.open(root/'deploy.lock',os.O_RDWR|os.O_NOFOLLOW),'rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if require_pending_binding and os.path.lexists(root / PENDING):
            raise ValueError('forward_binding_required')
        recheck_mode(root,config,command)
        with tempfile.TemporaryDirectory(prefix='.incoming-',dir=root) as temp:
            staged=unpack(stream,Path(temp),digest,SPEC)
            release=validate(staged,revision,digest)
            require_native_artifact(staged)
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
            if target.exists():
                validate_retained(staged,target)
                if previous is not None and Path(previous)==target and not is_prepared(target):
                    raise ValueError('current Base target is not prepared')
            prepare(staged,target,root,
                    lambda action, location: prepare_hook(lock.fileno(),location),
                    validate_retained)
            if not (target/'venv/bin/python').is_file():
                raise ValueError('existing Base target has no prepared Python')
            handoff_existing_test(root,config,command,previous,lock_fd=lock.fileno())
            if previous is None or Path(previous) != target:
                swap(root,target)
            # Wait for the existing supervisor command to acknowledge handoff,
            # never for the Base service to exit.
            subprocess.run(command,cwd=target,check=True,timeout=30,
                           env=os.environ|{'PYTHONDONTWRITEBYTECODE':'1'})
            # An acknowledged handoff is not health: leave the last prepared
            # archive and interpreter available for an explicit manual release.
    return release


def deploy(stream, revision, digest, *, root, config, hook=None, forward=None, require_pending_binding=False):
    if not re.fullmatch(r'[0-9a-f]{40}',revision):
        raise ValueError('invalid_release_revision')
    command=simple_launcher(config)
    checked_hook=Path(config)/'service-hook.sh'
    if hook is None:
        data=checked_hook.lstat()
        if not stat.S_ISREG(data.st_mode) or data.st_uid!=0 or data.st_mode&0o022:
            raise ValueError('untrusted_hook')
    if command is not None:
        if forward is not None:
            raise ValueError('forward_requires_transactional_launcher')
        def prepare_hook(fd, target):
            if hook is not None:
                return hook('prepare',target)
            return run_hook(checked_hook,'prepare',target,lock_fd=fd)
        return replace_release(stream,revision,digest,root=root,config=config,command=command,prepare_hook=prepare_hook,
                               require_pending_binding=require_pending_binding)
    def checked_dispatch(fd):
        recheck_mode(root,config,None)
        if hook is not None:
            return hook
        return lambda action,release: run_hook(checked_hook,action,release,lock_fd=fd)
    def checked_retention(fd):
        factory=bindings(root,(Store('base',retention_candidate),))
        return factory(fd) if factory is not None else None
    return common_deploy(stream,digest,root=root,spec=SPEC,
        validate=lambda staged:validate(staged,revision,digest),hook=None,retained=validate_retained,
        hook_factory=checked_dispatch,retention_factory=checked_retention,forward=forward,
        require_pending_binding=require_pending_binding)
