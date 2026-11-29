"""Fixed foreground launcher for a single portable release-control instance."""
import os
import re
from pathlib import Path
import selectors
import signal
import subprocess
import sys

_BOOTSTRAP = Path(__file__).resolve().parent
sys.path[:0] = [str(_BOOTSTRAP), str(_BOOTSTRAP.parent)]

from launch_pair import BASE_ENV, get
from release_core import checked_release, current_target
from update_pair import release_pair

LAUNCH = Path(__file__).resolve().with_name('launch_pair.py')
READY = b'Base and Visual HTTP smoke passed\n'


class Supervisor:
    def __init__(self, root, *, base_port, visual_port, runtime_env):
        self.root=Path(root)
        self.base_port,self.visual_port=base_port,visual_port
        self.env={k:runtime_env[k] for k in (*BASE_ENV,'MEMORY_VISUAL_STAGE') if k in runtime_env}
        self.process=None
        self.identity=None
        self.ready=False

    def stop(self):
        p=self.process
        try:
            if p is not None and p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid,signal.SIGKILL)
                    p.wait()
                    raise RuntimeError('previous supervisor required forced exit')
        finally:
            if p is not None:
                p.stdout.close()
            self.process=self.identity=None
            self.ready=False

    def select(self, location, pair):
        if str(location)!=current_target(self.root) or checked_release(self.root,pair.name)!=location or release_pair(location)!=pair:
            raise ValueError('launcher is not the exact selected pair')
        tag_path=location/'base'/'BASE_RELEASE_TAG'
        if tag_path.is_symlink() or not tag_path.is_file() or tag_path.stat().st_size>96:
            raise ValueError('portable Base release must contain its admitted tag')
        tag=tag_path.read_text(encoding='ascii')
        if not re.fullmatch(r'assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]{1,30})?\n',tag):
            raise ValueError('invalid released Base tag')
        self.stop()
        env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8',**self.env,
             'MEMORY_VISUAL_PORT':str(self.visual_port),'MEMORY_VISUAL_STATE_ROOT':str(location/'visual'),
             'ASSERTION_RUNTIME_GENERATION':pair.base_sha,'ASSERTION_RUNTIME_RELEASE':tag.strip()}
        self.process=subprocess.Popen([sys.executable,'-B',str(LAUNCH),str(location/'base'),
                                       str(location/'visual'),str(self.base_port),str(self.visual_port)],
                                      env=env,stdout=subprocess.PIPE,start_new_session=True)
        self.identity=pair

    def smoke(self, location, pair):
        p=self.process
        if (p is None or self.identity!=pair or str(location)!=current_target(self.root) or p.poll() is not None):
            return False
        if self.ready:
            return (get(self.base_port,'/api/v1/health','application/json')
                    and get(self.visual_port,'/visual/','text/html') and p.poll() is None)
        with selectors.DefaultSelector() as wait:
            wait.register(p.stdout,selectors.EVENT_READ)
            self.ready=bool(wait.select(25)) and os.read(p.stdout.fileno(),len(READY)+1)==READY and p.poll() is None
        return self.ready


def foreground(root, base_port, visual_port):
    """Fixed ExecStart for the already scoped/provisioned service."""
    from release_core import PENDING
    if os.path.lexists(root/PENDING):
        raise ValueError('configured receiver must recover pending release before boot')
    target=current_target(root)
    if target is None:
        raise ValueError('no protected release installed')
    location=Path(target)
    pair=release_pair(location)
    manager=Supervisor(root,base_port=base_port,visual_port=visual_port,runtime_env=os.environ)

    def terminate(*_):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,terminate)
    try:
        manager.select(location,pair)
        if not manager.smoke(location,pair):
            raise RuntimeError('paired HTTP smoke failed')
        if manager.process.wait()!=0:
            raise RuntimeError('paired foreground exited')
    except KeyboardInterrupt:
        pass
    finally:
        manager.stop()


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('base_port',type=int)
    p.add_argument('visual_port',type=int)
    foreground(**vars(p.parse_args()))
