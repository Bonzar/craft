"""Render the fixed Base receiver hook and one user unit for a trusted new image."""
import json
from pathlib import PurePosixPath
import re

from base_image_hook import UNIT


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

if __name__=='__main__':
    import argparse
    from pathlib import Path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('declaration',type=Path)
    parser.add_argument('staging',type=Path)
    args=parser.parse_args()
    result=render(json.loads(args.declaration.read_bytes()))
    args.staging.mkdir(mode=0o700)
    for name, data in result.items():
        f=args.staging/name
        with f.open('x',encoding='utf-8') as stream:
            stream.write(data)
    (args.staging/'service-hook.sh').chmod(0o755)
