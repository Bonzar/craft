"""Run exact original Base through rendered first-image hook under real systemd."""
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

from urllib.request import urlopen
import uuid
from zipfile import ZipFile

import base_payload
from base_image_hook import UNIT
from render_base_image import render

REV='9f4e95ddf7a5bcb99374f51fbdf0d19f81898da2'
DIGEST='9fa8cff42a79cad6bbea603857aefa810e4899dec2a137b063be8d5f16213c44'
ZIP='e8fa30f8515c097911e20e5cf6b787aec59798eb22849eec3c3ed0bd5ce2809d'
CONF=Path('/etc/assertion-release/bootstrap-base-fixture')
UNIT_PATH=Path('/etc/systemd/user')/UNIT
IMAGE=Path('/srv/assertion-base-commission-fixture')


def admin(*args):
    subprocess.run(['/usr/bin/sudo','-n','--',*args],check=True,timeout=30)


def manager(*args,check=True):
    return subprocess.run(['/usr/bin/systemctl','--user',*args],check=check,timeout=25)


def ports():
    with socket.socket() as a,socket.socket() as b,socket.socket() as c:
        for s in (a,b,c):
            s.bind(('127.0.0.1',0))
        return [s.getsockname()[1] for s in (a,b,c)]


def main():
    if (os.environ.get('GITHUB_ACTIONS')!='true' or os.environ.get('RUNNER_ENVIRONMENT')!='github-hosted'
            or os.environ.get('RUNNER_OS')!='Linux' or os.geteuid()==0):
        raise SystemExit('Disposable GitHub Linux runner required')
    if os.path.lexists(CONF) or os.path.lexists(UNIT_PATH) or os.path.lexists(IMAGE):
        raise RuntimeError('Refusing existing fixture destinations')
    work=Path(sys.argv[1]).resolve(strict=True)
    blob=work/'base.zip'
    if hashlib.sha256(blob.read_bytes()).hexdigest()!=ZIP:
        raise ValueError('wrong official Base ZIP')
    member=f'assertion-memory-qa-{REV}.tar.gz'
    archive=work/member
    with ZipFile(blob) as z:
        if sorted(z.namelist())!=sorted((member,member+'.sha256')):
            raise ValueError('unexpected official ZIP members')
        archive.write_bytes(z.read(member))
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=DIGEST:
        raise ValueError('wrong official Base archive')
    root=IMAGE/'release'
    browser,private,wrong=ports()
    uid=os.geteuid()
    os.environ['XDG_RUNTIME_DIR']=f'/run/user/{uid}'
    admin('/usr/bin/systemctl','start',f'user@{uid}.service')
    spec=dict(uid=uid,root=str(root),dependencies=str(CONF),wheels=str(CONF/'wheels'),
              wheel_lock=str(CONF/'locked.txt'),runtime_env=str(CONF/'base.env'),browser_port=browser)
    subprocess.run([*['/usr/bin/systemctl','--user'],'show-environment'],check=True,stdout=subprocess.DEVNULL,timeout=10)
    # Source dependency declarations come from exact original package bytes,
    # and are supplied to the fixture image as separate files.
    import tarfile
    declared={'approved-requirements-mcp.txt':'./prototypes/assertion_memory/requirements-mcp.txt',
              'approved-requirements-graph-lexical.txt':'./requirements-graph-lexical.txt'}
    with tarfile.open(archive) as tar:
        for destination,source in declared.items():
            with tar.extractfile(source) as stream:
                (work/destination).write_bytes(stream.read())
    settings={'stage':'test','state_directory':str(work/'db'),
              'public_origin':'https://fixture.example','browser_port':wrong,
              'private_port':private,'service':{'provider':'none'}}
    (work/'runtime.json').write_text(json.dumps(settings))
    (work/'base.env').write_text(f'ASSERTION_RUNTIME_CONFIG={work}/runtime.json\n'
       f'ASSERTION_RUNTIME_OWNER_PASSWORD={uuid.uuid4().hex}\n'
       f'ASSERTION_RUNTIME_PRIVATE_TOKEN={uuid.uuid4()}\n')

    def materialize(*, declaration_only=False):
        for name,contents in render(spec).items():
            if declaration_only != (name=='portable-base-image.json'):
                continue
            output=work/name
            output.write_text(contents)
            target=UNIT_PATH if name==UNIT else CONF/name
            admin('/usr/bin/install','-m','0755' if name=='service-hook.sh' else '0644',
                  str(output),str(target))
        manager('daemon-reload')

    def deploy():
        with archive.open('rb') as stream:
            return base_payload.deploy(stream,REV,DIGEST,root=root,config=CONF)

    try:
        admin('/usr/bin/install','-d','-m','0755',str(IMAGE))
        admin('/usr/bin/install','-d','-m','0700','-o',str(uid),str(root))
        (root/'releases').mkdir(mode=0o700)
        (root/'deploy.lock').touch(mode=0o600)
        admin('/usr/bin/install','-d','-m','0755',str(CONF/'wheels'))
        admin('/usr/bin/install','-m','0644',str(Path(__file__).with_name('base_image_hook.py')),str(CONF/'base_image_hook.py'))
        for name in declared:
            admin('/usr/bin/install','-m','0644',str(work/name),str(CONF/name))
        admin('/usr/bin/install','-m','0640','-g',str(os.getgid()),str(work/'base.env'),str(CONF/'base.env'))
        admin('/usr/bin/install','-m','0644',str(work/'locked.txt'),str(CONF/'locked.txt'))
        for wheel in sorted((work/'wheelhouse').glob('*.whl')):
            admin('/usr/bin/install','-m','0644',str(wheel),str(CONF/'wheels'/wheel.name))
        materialize(declaration_only=True)
        def commission(*, error=None):
            cmd=['/usr/bin/sudo','-n','--','/usr/bin/python3','-B',
                 str(Path(__file__).with_name('render_base_image.py')),
                 str(CONF/'portable-base-image.json'),'--commission']
            result=subprocess.run(cmd,timeout=10,capture_output=True,text=True)
            if error is None:
                if result.returncode:
                    raise RuntimeError(result.stderr)
            else:
                assert result.returncode and error in result.stderr, result.stderr
        marker=CONF/'portable-base-commissioned-v1.json'
        (root/'current').symlink_to('old')
        commission(error='refusing existing Base lane')
        assert not marker.exists()
        (root/'current').unlink()
        admin('/usr/bin/chmod','0644',str(CONF/'base.env'))
        commission(error='0640')
        assert not marker.exists()
        admin('/usr/bin/chmod','0640',str(CONF/'base.env'))
        commission()
        before=marker.read_bytes()
        materialize()
        try:
            deploy()
        except RuntimeError as e:
            if str(e)!='smoke':
                raise
        else:
            raise AssertionError('wrong readiness port must fail')
        assert not os.path.lexists(root/'current')
        assert manager('is-active',UNIT,check=False).returncode==3
        with socket.socket() as s:
            assert s.connect_ex(('127.0.0.1',wrong))!=0
        settings['browser_port']=browser
        (work/'runtime.json').write_text(json.dumps(settings))
        release=deploy()
        assert (root/'current').resolve()==root/'releases'/f'{REV}-{DIGEST}'
        assert manager('is-active',UNIT).returncode==0
        with urlopen(f'http://127.0.0.1:{browser}/api/v1/health',timeout=2) as response:
            assert response.status==200
        assert (work/'db/memory.sqlite3').is_file()
        assert marker.read_bytes()==before
        print('Stock Base receiver + rendered systemd user unit: first failure stopped, exact original restarted and ready')
    finally:
        manager('stop',UNIT,check=False)
        admin('/usr/bin/rm','-f',str(UNIT_PATH))
        admin('/usr/bin/rm','-rf',str(CONF),str(IMAGE))
        manager('daemon-reload')


if __name__=='__main__':
    main()
