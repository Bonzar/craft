"""Fresh-host-only fixed Visual drop-in and read-only empty-state witness."""
from errno import ECONNREFUSED
import os
from pathlib import Path
import socket
import subprocess

ROOT=Path('/var/lib/assertion-memory-visual')
SCOPE={'test': ('assertion-memory-visual-test.service',8829),
       'prod': ('assertion-memory-visual-prod.service',8830)}


def template(lane):
    unit,_=SCOPE[lane]
    root=ROOT/lane
    return unit+'.d/90-sequential-fresh.conf',f'''[Unit]
ConditionPathIsSymbolicLink={root}/current
ConditionPathIsSymbolicLink={root}/runtime/current

[Service]
KillMode=control-group
SendSIGKILL=yes
TimeoutStopSec=15s
'''


def address_refused(port):
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as stream:
        stream.settimeout(1)
        return stream.connect_ex(('127.0.0.1',port))==ECONNREFUSED


def bind_empty_inverse(lane, *, fixed_restart, show=None, refused=address_refused):
    """Bind only from the existing trusted controller, never wire arguments."""
    unit,port=SCOPE[lane]
    root=ROOT/lane
    if show is None:
        def show():
            return subprocess.check_output(('/usr/bin/systemctl','show',
                     '--property=ActiveState,MainPID,ControlGroup,KillMode,SendSIGKILL',unit),
                     text=True,timeout=3,env={'PATH':'/usr/bin:/bin','LANG':'C'})

    def empty():
        return not any(os.path.lexists(p) for p in (root/'current',root/'runtime/current'))

    def recover():
        if not empty():
            return False
        fixed_restart()
        expected = {'ActiveState':'inactive','MainPID':'0','ControlGroup':'',
                    'KillMode':'control-group','SendSIGKILL':'yes'}
        # Reject additional/duplicate/missing fields and unexpected process state.
        lines = show().splitlines()
        return (len(lines)==len(expected) and
                set(lines)=={f'{k}={v}' for k,v in expected.items()} and
                refused(port) is True and empty())
    return recover
