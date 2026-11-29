"""Foreground release-owned launcher. Expects already-verified, installed roots."""
import argparse
from contextlib import ExitStack
import http.client
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

BASE_ENV = ('ASSERTION_RUNTIME_CONFIG', 'ASSERTION_RUNTIME_OWNER_PASSWORD',
            'ASSERTION_RUNTIME_PRIVATE_TOKEN', 'ASSERTION_RUNTIME_RELEASE',
            'ASSERTION_RUNTIME_GENERATION')
VISUAL_ENV = ('MEMORY_VISUAL_STAGE','MEMORY_VISUAL_PORT','MEMORY_VISUAL_BASE_ORIGIN','MEMORY_VISUAL_STATE_ROOT',
              'CREDENTIALS_DIRECTORY')


def installed_file(root, name):
    entry = root/name
    if not entry.is_file() or entry.resolve(strict=True) != entry:
        raise ValueError('missing exact installed release entrypoint')
    return entry


def get(port, path, mime):
    client = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
    try:
        client.request('GET', path)
        r = client.getresponse()
        return r.status == 200 and r.getheader('Content-Type','').split(';')[0] == mime and bool(r.read(1))
    finally:
        client.close()


def serve(base, visual, base_browser_port, visual_port, *, smoke=get):
    base, visual = (p.resolve(strict=True) for p in (base, visual))
    if base == visual or not all(1 <= p <= 65535 for p in (base_browser_port,visual_port)) or base_browser_port == visual_port:
        raise ValueError('expected distinct package roots and loopback ports')
    # Use released service entrypoints, not caller-supplied commands.
    installed_file(base, 'prototypes/assertion_memory/portable_runtime.py')
    # A verified environment provisions the interpreter and installs pinned deps.
    python = base/'venv/bin/python'
    if not python.is_file():
        raise ValueError('missing Base installed interpreter')
    entry = installed_file(visual, 'asset-origin.py')
    configured = (os.environ['MEMORY_VISUAL_PORT'] == str(visual_port))
    if not configured:
        raise ValueError('Visual declared port differs from smoke target')
    fixed = {'PATH': '/usr/bin:/bin','LANG':'C.UTF-8','PYTHONDONTWRITEBYTECODE':'1'}
    base_env = fixed | {k:os.environ[k] for k in BASE_ENV if k in os.environ}
    visual_env = fixed | {k:os.environ[k] for k in VISUAL_ENV if k in os.environ}
    previous = signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    def stop(child):
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    try:
        with ExitStack() as cleanup:
            children = []
            for argv, root, env in (
                ([python,'-B','-m','prototypes.assertion_memory.portable_runtime'],base,base_env),
                ([sys.executable,'-I','-B',entry],visual,visual_env),
            ):
                child = subprocess.Popen(argv,cwd=root,env=env,stdout=sys.stderr)
                cleanup.callback(stop,child)
                children.append(child)
            deadline = time.monotonic()+20
            while all(child.poll() is None for child in children):
                try:
                    if smoke(base_browser_port,'/api/v1/health','application/json') and smoke(visual_port,'/visual/','text/html'):
                        break
                except (OSError,http.client.HTTPException):
                    pass
                if time.monotonic()>=deadline:
                    raise RuntimeError('paired HTTP smoke failed')
                time.sleep(.15)
            else:
                raise RuntimeError('release process exited before paired smoke')
            print('Base and Visual HTTP smoke passed',flush=True)
            while all(child.poll() is None for child in children):
                time.sleep(.25)
            raise RuntimeError('release process exited')
    except KeyboardInterrupt:
        return
    finally:
        signal.signal(signal.SIGTERM,previous)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base',type=Path)
    parser.add_argument('visual',type=Path)
    parser.add_argument('base_browser_port',type=int)
    parser.add_argument('visual_port',type=int)
    serve(**vars(parser.parse_args()))
