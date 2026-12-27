"""Docker-only offline integration check. No production volumes or network."""
import json
import os
import select
import socket
import subprocess as sp
import sys

python = [sys.executable, '-IB']
operator = dict(user=1002, group=1003, extra_groups=(), cwd='/tmp',
                env={'PATH':'/usr/local/bin:/usr/bin:/bin', 'HOME':'/home/codex',
                     'TERM':'xterm-256color'})
client = python + ['/console/codex']


def check(count):
    init = {'id': 1, 'method': 'initialize',
            'params': {'clientInfo': {'name': 'offline', 'version': '1'}}}
    procs = []
    try:
        for _ in range(count):
            p = sp.Popen(client + ['app-server', '--listen', 'stdio://'], **operator,
                         stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE, text=True)
            procs.append(p)
            p.stdin.write(json.dumps(init) + '\n')
            p.stdin.flush()
        for p in procs:
            assert select.select([p.stdout], [], [], 15)[0]
            event = json.loads(p.stdout.readline())
            assert event['id'] == 1 and '0.180.0' in event['result']['userAgent']
            assert event['result']['codexHome'] == '/home/codex/operator'
        assert all(p.poll() is None for p in procs)
        for p in procs:
            _, err = p.communicate('{"method":"initialized","params":{}}\n', timeout=10)
            assert p.returncode == 0
            assert 'failed to install system skills' not in err, 'skills conflict'
            assert 'WARNING: proceeding' not in err, 'PATH warning'
            print('initialize ok, bubblewrap diagnostic:', 'bubblewrap' in err)
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
            p.wait()


def main():
    sp.run(python + ['-c', 'import os; os.mkdir("/home/codex/operator",0o700)'],
           **operator, check=True)
    listener = socket.socket(socket.AF_UNIX)
    os.setegid(1003)
    os.umask(0o117)
    listener.bind('/console/console.sock')
    os.umask(0o077)
    os.setegid(0)
    listener.listen(8)
    opts = dict(operator, env=dict(operator['env'], LISTENER_FD=str(listener.fileno())))
    server = sp.Popen(python + ['/opt/console_server.py'], pass_fds=(listener.fileno(),), **opts)
    listener.close()
    try:
        login = sp.run(client + ['login', 'status'], **operator, input=b'',
                       capture_output=True, timeout=8)
        assert login.returncode == 1 and login.stderr.strip() == b'Not logged in'
        check(1)
        for _ in range(3):
            check(2)
        probe = sp.run(client + ['sandbox', 'linux', '--', '/bin/echo', 'sandbox-check'],
                       **operator, input=b'', capture_output=True, timeout=10)
        if b'No permissions to create a new namespace' in probe.stderr:
            raise SystemExit('sandbox failed: user namespace unavailable')
        if probe.returncode or probe.stdout != b'sandbox-check\n':
            raise SystemExit('sandbox failed: command did not produce the expected receipt')
        print('sandbox command ok')
    finally:
        os.setuid(1002)
        server.terminate()
        server.wait(5)


if __name__ == '__main__':
    main()
