"""Render the fixed Base receiver hook and one user unit for a trusted new image."""
import fcntl
import json
import os
from pathlib import Path
from pathlib import PurePosixPath
import re

from base_image_hook import UNIT, binding, lock_identity, protected


def path(raw):
    if (type(raw) is not str or not re.fullmatch(r'/[A-Za-z0-9._/-]+',raw)
            or str(PurePosixPath(raw))!=raw or '..' in PurePosixPath(raw).parts):
        raise ValueError('unsafe fixed Base image path')
    return raw


def render(spec):
    keys={'uid','root','dependencies','wheels','wheel_lock','browser_port','runtime_env'}
    if type(spec) is not dict or spec.keys()!=keys:
        raise ValueError('incomplete fixed Base image specification')
    uid,port=spec['uid'],spec['browser_port']
    if type(uid) is not int or uid<1 or type(port) is not int or not 1024<=port<=65535:
        raise ValueError('invalid Base identity or port')
    root,config,wheels,lock,env=(path(spec[k]) for k in
                                ('root','dependencies','wheels','wheel_lock','runtime_env'))
    if (not config.startswith('/etc/') or not lock.startswith(config+'/')
            or not wheels.startswith(config+'/') or not env.startswith(config+'/')
            or root.startswith(config+'/') or config.startswith(root+'/')):
        raise ValueError('Base image configuration must be independent of release bytes')
    exe=f'/usr/bin/python3 -I -B {config}/base_image_hook.py'
    return {'portable-base-image.json':json.dumps(spec,sort_keys=True)+'\n',
            'service-hook.sh':f'#!/bin/sh\nexec {exe} "$@"\n',
            UNIT:f'''[Unit]
Description=Portable Base from current admitted release
ConditionPathIsSymbolicLink={root}/current

[Service]
Type=simple
EnvironmentFile={env}
ExecStart={exe} launch
KillMode=control-group
SendSIGKILL=yes
TimeoutStopSec=15s
NoNewPrivileges=yes
Restart=on-failure

[Install]
WantedBy=default.target
'''}

def commission(spec):
    """Commit only the fixed root-owned marker, on a pristine locked lane."""
    render(spec)
    if os.geteuid()!=0:
        raise ValueError('trusted image owner required')
    root=Path(spec['root'])
    config=Path(spec['dependencies'])
    marker=config/'portable-base-commissioned-v1.json'
    lock=root/'deploy.lock'
    with os.fdopen(os.open(lock,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
        if not os.path.samestat(os.fstat(stream.fileno()),lock_identity(root,spec['uid'])):
            raise ValueError('Base lock changed')
        fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        data=binding(spec)
        if (os.path.lexists(root/'current') or os.path.lexists(root/'.activation-pending-v1')
                or (root/'releases').resolve(strict=True)!=root/'releases'
                or any((root/'releases').iterdir())):
            raise ValueError('refusing existing Base lane')
        expected=config/'portable-base-image.json'
        protected(expected)
        if expected.read_bytes()!=render(spec)['portable-base-image.json'].encode():
            raise ValueError('rendered Base declaration not installed exactly')
        flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW
        with os.fdopen(os.open(marker,flags,0o644),'w',encoding='ascii') as out:
            json.dump(data,out,sort_keys=True)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        parent=os.open(config,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)


if __name__=='__main__':
    import argparse
    from pathlib import Path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('declaration',type=Path)
    parser.add_argument('staging',type=Path,nargs='?')
    parser.add_argument('--commission',action='store_true')
    args=parser.parse_args()
    spec=json.loads(args.declaration.read_bytes())
    if args.commission:
        if args.staging is not None:
            parser.error('commission does not stage files')
        commission(spec)
        raise SystemExit(0)
    if args.staging is None:
        parser.error('staging destination required')
    result=render(spec)
    args.staging.mkdir(mode=0o700)
    for name, data in result.items():
        f=args.staging/name
        with f.open('x',encoding='utf-8') as stream:
            stream.write(data)
    (args.staging/'service-hook.sh').chmod(0o755)
