"""Read-only post-install check. Run over SSH as the normal operator."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import tempfile


def service_state():
    units = ['craft-codex', 'craft-codex-base-test', 'craft-codex-base-prod',
             'craft-vless']
    rows = subprocess.check_output(
        ['systemctl', 'show', '-p', 'ActiveState,MainPID,NRestarts,Id', *units],
        text=True, timeout=5)
    if rows.splitlines().count('ActiveState=active') != len(units):
        raise SystemExit('A required service is not active')
    return rows


def check(directory):
    version = subprocess.check_output(['codex', '--version'], cwd=directory,
                                      text=True, timeout=10).strip()
    if version != 'codex-cli 0.180.0':
        raise SystemExit('Unexpected CLI version')
    with tempfile.TemporaryFile() as output, subprocess.Popen(['codex', 'doctor', '--network-only', '--json'],
                          cwd=directory, stdout=output,
                          stderr=subprocess.DEVNULL) as proc:
        seen = False
        deadline = time.monotonic() + 40
        try:
            while proc.poll() is None and not seen and time.monotonic() < deadline:
                rows = subprocess.check_output(
                    ['ss', '-Htnp', 'state', 'established', 'dport = :18485'],
                    text=True, timeout=3)
                seen = any(f'pid={proc.pid},' in row and
                           '127.0.0.1:18485' in row for row in rows.splitlines())
                time.sleep(0.01)
            proc.wait(timeout=max(1, deadline-time.monotonic()))
        finally:
            if proc.poll() is None:
                proc.kill()
        output.seek(0)
        try:
            checks = json.load(output)['checks']
        except (ValueError, KeyError):
            print(directory, 'Doctor failed', proc.returncode)
            return False, False
    http = checks['network.provider_reachability']['status']
    ws = checks['network.websocket_reachability']['status']
    print(directory, version, 'CLI-loopback-observed', seen, 'HTTP', http, 'WS', ws)
    return seen and http == 'ok' and proc.returncode == 0, ws == 'ok'


if __name__ == '__main__':
    if not os.getuid() or shutil.which('codex') != '/usr/local/bin/codex':
        raise SystemExit('Expected ordinary SSH user and system CLI')
    before = service_state()
    try:
        results = [check(path) for path in (Path.home(), Path('/tmp'))]
    finally:
        if before != service_state():
            raise SystemExit('Service state changed during the check')
    if not all(ok for ok, _ in results):
        raise SystemExit('HTTP route unconfirmed')
    if not all(ws for _, ws in results):
        raise SystemExit('HTTP route observed, WebSocket degraded')
