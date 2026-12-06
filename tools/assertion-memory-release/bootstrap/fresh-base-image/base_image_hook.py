"""Fixed first-image Base lifecycle; installed only by trusted image builder."""
import fcntl
import json
import os
from pathlib import Path
import re
import pwd
import stat
import subprocess
import time
from urllib.request import build_opener, ProxyHandler

UNIT='assertion-memory-portable-base.service'
CONTROL=('/usr/bin/systemctl','--user')
ID=re.compile(r'([a-f0-9]{40})-([a-f0-9]{64})')
TAG=re.compile(rb'assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?\n')
PIN=re.compile(r'[A-Za-z0-9_.-]+==[A-Za-z0-9_.+!-]+(?: --hash=sha256:[a-f0-9]{64})+')


def protected(path, directory=False):
    info=path.lstat()
    if ((not stat.S_ISDIR(info.st_mode) if directory else not stat.S_ISREG(info.st_mode))
            or info.st_uid!=0 or info.st_mode&0o022 or
            (not directory and info.st_nlink!=1) or path.resolve(strict=True)!=path):
        raise ValueError('untrusted installed Base image input')


def ancestry(path):
    for parent in reversed(path.parents):
        protected(parent, True)


def lock_identity(root, uid):
    info=(root/'deploy.lock').lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid!=uid
            or info.st_mode&0o077 or info.st_nlink!=1):
        raise ValueError('untrusted Base release lock')
    return info


def binding(spec):
    root=Path(spec['root'])
    config=Path(spec['dependencies'])
    env=Path(spec['runtime_env'])
    for path in (root,config,env):
        ancestry(path)
    r=root.lstat()
    if (root.resolve(strict=True)!=root or not stat.S_ISDIR(r.st_mode)
            or r.st_uid!=spec['uid'] or r.st_mode&0o022):
        raise ValueError('untrusted scoped Base release root')
    protected(config, True)
    protected(env)
    info=env.lstat()
    if stat.S_IMODE(info.st_mode)!=0o640 or info.st_gid!=pwd.getpwuid(spec['uid']).pw_gid:
        raise ValueError('Base environment file must be root:service-group 0640')
    lock=lock_identity(root,spec['uid'])
    return {'schema':1,'spec':spec,'root_inode':[r.st_dev,r.st_ino],
            'lock_inode':[lock.st_dev,lock.st_ino],'unit':UNIT}


def require_binding(spec, config):
    if config!=Path(spec['dependencies'])/'portable-base-image.json':
        raise ValueError('Base configuration path does not match immutable binding')
    marker=config.with_name('portable-base-commissioned-v1.json')
    protected(marker)
    if marker.stat().st_size>4096 or json.loads(marker.read_bytes())!=binding(spec):
        raise ValueError('wrong fresh-image commissioning binding')


def selected(root, path):
    if path.parent!=root/'releases' or not ID.fullmatch(path.name) or path.resolve(strict=True)!=path:
        raise ValueError('not an admitted physical Base layout')
    return path


def assert_lock(root):
    # Receiver owns and passes its existing deploy lock; check that it really
    # is held before affecting the fixed service. Never create a new lock.
    lock=root/'deploy.lock'
    with os.fdopen(os.open(lock,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077 or info.st_nlink!=1:
            raise ValueError('untrusted Base release lock')
        # /proc exposes the receiver's separately inherited descriptor.
        others=[]
        for entry in Path('/proc/self/fd').iterdir():
            fd=int(entry.name)
            if fd==f.fileno():
                continue
            try:
                if os.path.samestat(info,os.fstat(fd)):
                    others.append(fd)
            except OSError:
                continue
        if len(others)!=1:
            raise ValueError('receiver lock descriptor not inherited')
        try:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
    raise ValueError('Base release lock not held')


def run(spec, verb, supplied=None):
    root=Path(spec['root'])
    if root.resolve(strict=True)!=root or os.geteuid()!=spec['uid'] or os.geteuid()==0:
        raise ValueError('wrong fixed Base service identity')
    active=root/'current'
    if verb=='launch':
        release=selected(root,active.resolve(strict=True))
        tag=(release/'BASE_RELEASE_TAG').read_bytes()
        if not TAG.fullmatch(tag):
            raise ValueError('invalid admitted Base tag')
        env=os.environ|{'ASSERTION_RUNTIME_RELEASE':tag[:-1].decode(),
                        'ASSERTION_RUNTIME_GENERATION':ID.fullmatch(release.name)[2]}
        python=str(release/'venv/bin/python')
        os.chdir(release)
        os.execve(python,(python,'-B','-m','prototypes.assertion_memory.portable_runtime'),env)
    assert_lock(root)
    release=selected(root,Path(supplied))
    if verb=='prepare':
        config,wheels,lock=map(Path,(spec['dependencies'],spec['wheels'],spec['wheel_lock']))
        protected(config,True)
        protected(wheels,True)
        protected(lock)
        for known,packaged in (
                ('approved-requirements-mcp.txt','prototypes/assertion_memory/requirements-mcp.txt'),
                ('approved-requirements-browser-api.txt','prototypes/assertion_memory/requirements-browser-api.txt')):
            approved=config/known
            protected(approved)
            if approved.read_bytes()!=(release/packaged).read_bytes():
                raise ValueError('Base requirements differ from trusted wheel image')
        raw=lock.read_bytes()
        if not 0<len(raw)<=262144:
            raise ValueError('invalid offline wheel size')
        rows=raw.decode('ascii').splitlines()
        if not rows or not all(PIN.fullmatch(row) for row in rows):
            raise ValueError('invalid offline wheel pins')
        for item in wheels.iterdir():
            protected(item)
            if item.suffix!='.whl':
                raise ValueError('unexpected wheelhouse item')
        venv=release/'venv'
        if venv.is_symlink() or (venv.exists() and not venv.is_dir()):
            raise ValueError('untrusted prepared venv')
        subprocess.run(['/usr/bin/python3','-m','venv','--clear',str(venv)],check=True)
        python=str(venv/'bin/python')
        subprocess.run([python,'-m','pip','--isolated','install','--no-index','--no-deps',
                        '--require-hashes','--only-binary=:all:','--find-links',str(wheels),
                        '-r',str(lock)],check=True)
        subprocess.run([python,'-m','pip','--isolated','check'],check=True)
    elif verb=='stop':
        if os.path.lexists(active):
            raise ValueError('first-install stop requires no active pointer')
        subprocess.run([*CONTROL,'stop',UNIT],check=True)
    elif verb in ('restart','restore','smoke'):
        if active.resolve(strict=True)!=release:
            raise ValueError('Base service action requires exact selected release')
        if verb!='smoke':
            subprocess.run([*CONTROL,'restart',UNIT],check=True)
            return
        opener=build_opener(ProxyHandler({}))
        for _ in range(40):
            try:
                pid=int(subprocess.check_output([*CONTROL,'show','--property=MainPID','--value',UNIT]))
                if pid<=1 or Path(f'/proc/{pid}/cwd').resolve(strict=True)!=release:
                    raise ValueError('wrong Base service process')
                with opener.open(f"http://127.0.0.1:{spec['browser_port']}/api/v1/health",timeout=1) as response:
                    if response.status==200 and int(subprocess.check_output(
                            [*CONTROL,'show','--property=MainPID','--value',UNIT]))==pid:
                        return
            except (OSError,ValueError,subprocess.SubprocessError):
                pass
            time.sleep(.2)
        raise RuntimeError('Base process generation/health not confirmed')
    else:
        raise ValueError('unsupported fixed Base lifecycle action')


if __name__=='__main__':
    import sys
    config=Path(__file__).parent/'portable-base-image.json'
    ancestry(config)
    protected(config)
    if not ((len(sys.argv)==2 and sys.argv[1]=='launch') or
            (len(sys.argv)==3 and sys.argv[1] in ('prepare','restart','restore','smoke','stop'))):
        raise SystemExit('fixed Base lifecycle action required')
    spec=json.loads(config.read_bytes())
    require_binding(spec,config)
    run(spec,*sys.argv[1:])
