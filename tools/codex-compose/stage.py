"""Run from the trusted deployment checkout. One root-owned release store per target."""
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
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

def stack(root, version, *args):
    require(re.fullmatch('[0-9a-f]{24}',version))
    d = root/version
    protected(d/'bin')
    protected(d/'image')
    image = (d/'image').read_text()
    require(digest(d,image) == version)
    name = 'craft-console-'+hashlib.sha256(str(d).encode()).hexdigest()[:20]
    env = dict(PATH='/usr/bin:/bin:/usr/local/bin',HOME='/root',
               CRAFT_CODEX_IMAGE=image,CRAFT_CONSOLE_DIR=str(d/'bin'),
               CRAFT_SELECTOR_FILE=os.environ['CRAFT_SELECTOR_FILE'],
               XRAY_LOCAL_PORT=os.environ['XRAY_LOCAL_PORT'])
    return sp.run(['/usr/bin/docker','compose','--env-file','/dev/null','-p',name,
                   '-f','compose.yaml','-f','compose.operator.yaml',*args],
                  cwd=d,env=env,capture_output=True,timeout=75,check=True)

def stop(root, version):
    stack(root,version,'down','--volumes','--timeout','3')

def verify(bin_dir):
    result = sp.run([str(bin_dir/'codex'),'--version'], user=1002,group=1003,
                    extra_groups=(),env={'PATH':'/usr/bin:/bin'},cwd='/',
                    capture_output=True,timeout=8,check=True)
    require(result.stdout.strip()==b'codex-cli 0.180.0')

def activate(root, version):
    current = root/'current'
    require(not current.exists() or current.is_symlink())
    old = os.readlink(current) if current.is_symlink() else None
    require(old is None or re.fullmatch('[0-9a-f]{24}/bin',old))
    def switch(target):
        tmp = root/('.link-'+os.urandom(8).hex())
        tmp.symlink_to(target)
        os.replace(tmp,current)
    try:
        stack(root,version,'up','--wait','--wait-timeout','50')
        verify(root/version/'bin')
        switch(version+'/bin')
        verify(current)
    except BaseException:
        if old is not None:
            switch(old)
        elif current.is_symlink():
            current.unlink()
        if old != version+'/bin':
            stop(root,version)
        raise
    if old and old != version+'/bin':
        stop(root,old.split('/')[0])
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
    activate(root,version)
