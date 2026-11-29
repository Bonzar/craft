"""GitHub-hosted test VM only; synthetic static/runtime content."""
import os
from pathlib import Path
import pwd
import subprocess
import tempfile
from urllib.request import urlopen

import runtime_joint
import sequential_fresh_unit as fresh

UNIT='assertion-visual-fresh-fixture.service'
PORT=18829
MANAGER='/usr/bin/systemctl'


def privileged(*argv):
    subprocess.run(('/usr/bin/sudo','-n','--',*argv),check=True,timeout=25)


def main():
    if (os.environ.get('GITHUB_ACTIONS')!='true'
            or os.environ.get('RUNNER_ENVIRONMENT')!='github-hosted'
            or os.environ.get('RUNNER_OS')!='Linux' or os.geteuid()==0):
        raise SystemExit('Disposable GitHub-hosted Linux VM required')
    with tempfile.TemporaryDirectory(prefix='visual-fresh-') as tmp:
        root=Path(tmp)
        visual=root/'test'
        runtime=visual/'runtime'
        target={'static':'releases/'+'a'*64,'runtime':'versions/'+'b'*64}
        (visual/target['static']).mkdir(parents=True)
        (runtime/target['runtime']).mkdir(parents=True)
        (visual/'deploy.lock').touch(mode=0o600)
        entry=runtime/target['runtime']/'asset-origin.py'
        entry.write_text(f"""
from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'fixture')
HTTPServer(('127.0.0.1',{PORT}),Handler).serve_forever()
""")
        fresh.ROOT=root
        fresh.SCOPE={'test':(UNIT,PORT)}
        suffix, dropin=fresh.template('test')
        user=pwd.getpwuid(os.getuid()).pw_name
        unit=root/'fixture.service'
        conf=root/'fixture.conf'
        unit.write_text(f'[Service]\nUser={user}\nExecStart=/usr/bin/python3 -B {runtime}/current/asset-origin.py\n')
        conf.write_text(dropin)
        destination=Path('/etc/systemd/system')/UNIT
        drop=destination.parent/suffix
        if os.path.lexists(destination) or os.path.lexists(drop.parent):
            raise RuntimeError('Refusing existing unit or drop-in')
        restarts=[]
        def restart():
            privileged(MANAGER,'restart',UNIT)
            restarts.append(1)
        def smoke(_):
            # Type=simple reports active before Python has bound its socket.
            import time
            for _ in range(40):
                try:
                    with urlopen(f'http://127.0.0.1:{PORT}/',timeout=1) as response:
                        assert response.read()==b'fixture'
                    return
                except OSError:
                    time.sleep(.1)
            raise RuntimeError('Synthetic HTTP listener failed')
        def reject(state):
            smoke(state)
            raise ValueError('intentional fixture readiness rejection')
        inverse=fresh.bind_empty_inverse('test',fixed_restart=restart)
        def activate(witness):
            return runtime_joint.run(visual,runtime,target,validate=lambda p:p.name,
                                     restart=restart,smoke=witness,stop_and_verify=inverse)
        try:
            privileged('/usr/bin/install','-m','0644',str(unit),str(destination))
            privileged('/usr/bin/install','-D','-m','0644',str(conf),str(drop))
            privileged(MANAGER,'daemon-reload')
            assert fresh.address_refused(PORT)
            try:
                activate(reject)
            except RuntimeError as e:
                assert 'empty state restored' in str(e), str(e)
            else:
                raise AssertionError('Expected first start to roll back')
            assert fresh.address_refused(PORT)
            assert not any(os.path.lexists(p/'current') for p in (visual,runtime))
            assert activate(smoke)==target
            assert activate(smoke)==target
            assert len(restarts)==3
            print('systemd first start, verified empty inverse and smoke-only replay passed')
        finally:
            privileged(MANAGER,'stop',UNIT)
            privileged('/usr/bin/rm','-f',str(drop),str(destination))
            privileged('/usr/bin/rmdir','--ignore-fail-on-non-empty',str(drop.parent))
            privileged(MANAGER,'daemon-reload')


if __name__=='__main__':
    main()
