"""Run from the trusted deployment checkout. One root-owned release store per target."""
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess as sp
import sys
import tempfile

FILES = ('entry.py','console_server.py','transport.py','tty_exec.py','preflight.py',
         'codex','compose.yaml','compose.operator.yaml')

def require(ok):
    if not ok:
        raise SystemExit('invalid stage or failed check')

def protected(path):
    require(path.is_absolute() and path.resolve() == path)
    for p in (path,*path.parents):
        require(not p.stat().st_uid and not p.stat().st_mode & 0o022)

def digest(src, image):
    require(re.fullmatch('sha256:[0-9a-f]{64}',image))
    h = hashlib.sha256(image.encode())
    for name in FILES:
        protected(src/name)
        h.update(hashlib.sha256((src/name).read_bytes()).digest())
    return h.hexdigest()[:24]

def prepare(root, src, image):
    version = digest(src,image)
    release = root/version
    if not release.exists():
        temp = Path(tempfile.mkdtemp(dir=root))
        try:
            for name in FILES:
                shutil.copyfile(src/name,temp/name)
                (temp/name).chmod(0o444)
            (temp/'image').write_text(image)
            (temp/'bin').mkdir()
            (temp/'bin').chmod(0o711)
            temp.chmod(0o711)
            require(digest(temp,image) == version)
            temp.rename(release)
        finally:
            if temp.exists():
                shutil.rmtree(temp)
    return version

def operator_profile(root):
    protected(root)
    path = root/'operator-profile'
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 1002
            and stat.S_IMODE(info.st_mode) == 0o700)
    return str(path)

def stack(root, version, *args):
    require(re.fullmatch('[0-9a-f]{24}',version))
    d = root/version
    protected(d/'bin')
    protected(d/'image')
    image = (d/'image').read_text()
    require(digest(d,image) == version)
    name = 'craft-console-'+hashlib.sha256(str(d).encode()).hexdigest()[:20]
    env = dict(PATH='/usr/bin:/bin:/usr/local/bin',HOME='/root',
               CRAFT_OPERATOR_PROFILE=operator_profile(root),
               CRAFT_CODEX_IMAGE=image,CRAFT_CONSOLE_DIR=str(d/'bin'),
               CRAFT_SELECTOR_FILE=os.environ['CRAFT_SELECTOR_FILE'],
               XRAY_LOCAL_PORT=os.environ['XRAY_LOCAL_PORT'])
    return sp.run(['/usr/bin/docker','compose','--env-file','/dev/null','-p',name,
                   '-f','compose.yaml','-f','compose.operator.yaml',*args],
                  cwd=d,env=env,capture_output=True,timeout=75,check=True)

def stop(root, version):
    stack(root,version,'down','--volumes','--timeout','3')

def verify(bin_dir):
    def invoke(*args):
        return sp.run([str(bin_dir/'codex'), *args], user=1002, group=1003,
                      extra_groups=(), env={'PATH':'/usr/bin:/bin'}, cwd='/',
                      stdin=sp.DEVNULL, capture_output=True, timeout=8, check=True)
    require(invoke('--version').stdout.strip() == b'codex-cli 0.180.0')
    login = invoke('login', 'status')
    require((login.stdout + login.stderr).strip() == b'Logged in using ChatGPT')

def publish_client(root, link):
    protected(link.parent)
    target = root/'current'/'codex'
    if link.is_symlink() and link.readlink() == target:
        return False
    require(not os.path.lexists(link))
    link.symlink_to(target)
    return True

def sync_dir(root):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def record(root, old, version):
    # Only called while holding the release-store lock.
    with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as tmp:
        tmp.write((old or "-") + " " + version)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, root / ".pending")
    sync_dir(root)


def reconcile(root, current, link, *, recovering=False, requested=None):
    pending = root / ".pending"
    if not os.path.lexists(pending):
        return
    require(not pending.is_symlink() and pending.is_file())
    match = re.fullmatch(r"(-|[0-9a-f]{24}) ([0-9a-f]{24})", pending.read_text())
    require(match is not None)
    old, new = match.groups()
    active = current.split("/")[0] if current else "-"
    require(active in (old, new))
    if recovering and active == new and old == requested and old != new:
        # Explicit rollback must remain possible even when new is unhealthy.
        stack(root, old, 'up', '--wait', '--wait-timeout', '50')
        verify(root / old / 'bin')
        switch(root, old + '/bin')
        active = old
    if recovering and active != "-":
        # A crash may have happened before testing the current pointer.
        verify(root / "current")
        if link is not None and os.path.lexists(link):
            require(link.is_symlink() and link.readlink() == root / "current" / "codex")
            verify(link.parent)
    inactive = new if active == old else old
    if inactive not in ("-", active):
        stop(root, inactive)
    pending.unlink()
    sync_dir(root)
    return active


def switch(root, target):
    tmp = root/('.link-'+os.urandom(8).hex())
    tmp.symlink_to(target)
    os.replace(tmp, root/'current')
    sync_dir(root)


def activate(root, version, link=None):
    current = root/'current'
    require(not current.exists() or current.is_symlink())
    old = os.readlink(current) if current.is_symlink() else None
    require(old is None or re.fullmatch('[0-9a-f]{24}/bin',old))
    require(re.fullmatch('[0-9a-f]{24}', version))
    restored = reconcile(root, old, link, recovering=True, requested=version)
    if restored == version and (link is None or link.is_symlink()):
        print('recovered', version, flush=True)
        return
    old = os.readlink(current) if current.is_symlink() else None
    if old != version + "/bin":
        record(root, old.split("/")[0] if old else None, version)
    installed = False
    try:
        stack(root,version,'up','--wait','--wait-timeout','50')
        verify(root/version/'bin')
        switch(root, version+'/bin')
        verify(current)
        if link is not None:
            installed = publish_client(root, link)
            verify(link.parent)
    except BaseException:
        if installed and link.is_symlink() and link.readlink() == current/'codex':
            link.unlink()
        if old is not None:
            switch(root, old)
        elif current.is_symlink():
            current.unlink()
        sync_dir(root)
        if old != version+'/bin':
            reconcile(root, old, link)
        raise
    reconcile(root, version+'/bin', link)
    print('active',version,'previous',old.split('/')[0] if old else 'none',flush=True)

if __name__ == '__main__':
    require(os.getuid()==0 and len(sys.argv) in (2,3))
    os.umask(0o077)
    root = Path(sys.argv[1])
    protected(root)
    fd = os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    version = sys.argv[2] if len(sys.argv)==3 else prepare(
        root,Path(__file__).resolve().parent,os.environ['CRAFT_CODEX_IMAGE'])
    activate(root,version,Path("/usr/local/bin/codex"))
