"""Render fresh-host units without installing, granting privileges or contacting a host."""
import argparse
import json
from pathlib import PurePosixPath
import re

WORD = re.compile(r'[a-z_][a-z0-9_-]{0,30}')
SAFE_PATH = re.compile(r'/[A-Za-z0-9._/-]+')
FIELDS = {'service_user','pair_root','controller_root','python','runtime_environment','base_state_dir',
          'base_browser_port','base_private_port','visual_port'}


def safe_path(value):
    if type(value) is not str or not SAFE_PATH.fullmatch(value):
        raise ValueError('unsafe systemd path')
    path = PurePosixPath(value)
    if str(path) != value or path.root != '/' or '..' in path.parts:
        raise ValueError('noncanonical systemd path')
    return str(path)


def render(spec):
    if type(spec) is not dict or spec.keys() != FIELDS:
        raise ValueError('unexpected host configuration fields')
    user=spec['service_user']
    if type(user) is not str or not WORD.fullmatch(user) or user=='root':
        raise ValueError('existing unprivileged service identity required')
    root,control,python,env=map(safe_path,(spec['pair_root'],spec['controller_root'],
                          spec['python'],spec['runtime_environment']))
    state=safe_path(spec['base_state_dir'])
    if state in (root,control) or any(PurePosixPath(x).is_relative_to(state) or PurePosixPath(state).is_relative_to(x)
                                     for x in (root,control)):
        raise ValueError('persistent state must be independent of release and controller roots')
    if len({root,control,python,env})!=4 or any(PurePosixPath(x).is_relative_to(root)
                                                for x in (control,python,env)):
        raise ValueError('controller and environment must be independent of pair archive')
    ports=tuple(spec[k] for k in ('base_browser_port','base_private_port','visual_port'))
    if any(type(port) is not int or not 1024<=port<=65535 for port in ports) or len(set(ports))!=3:
        raise ValueError('expected three distinct unprivileged loopback ports')
    b,m,v=ports
    launcher=control+'/tools/assertion-memory-release/bootstrap/supervisor_pair.py'
    unit=f'''[Unit]
Description=Assertion Memory admitted portable release pair
After=network.target
ConditionPathIsSymbolicLink={root}/current

[Service]
Type=simple
User={user}
Group={user}
EnvironmentFile={env}
ExecStart={python} -I -B {launcher} {root} {b} {v}
Restart=on-failure
TimeoutStopSec=15
KillMode=control-group
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths={root} {state}
UMask=0077

[Install]
WantedBy=multi-user.target
'''
    return {'assertion-memory-pair.service':unit,
            'assertion-memory-pair-locations.conf': nginx_locations(b,v),
            'ingress-targets.json':json.dumps({'schema':1,
                'routes':[
                    {'prefix':'/api/v1/','upstream':f'http://127.0.0.1:{b}'},
                    {'exact':'/visual','upstream':f'http://127.0.0.1:{v}'},
                    {'prefix':'/visual/','upstream':f'http://127.0.0.1:{v}'}]},sort_keys=True)+'\n'}


def nginx_locations(base_browser, visual):
    """Include only inside the independently provisioned canonical TLS server."""
    if any(type(port) is not int or not 1024<=port<=65535 for port in (base_browser,visual)) or base_browser==visual:
        raise ValueError('invalid browser upstreams')
    def location(selector,port,stream=False):
        lines=[f'location {selector} {{',
               f'    proxy_pass http://127.0.0.1:{port};',
               '    proxy_http_version 1.1;',
               '    proxy_set_header Connection "";',
               '    proxy_set_header Host $http_host;',
               '    proxy_set_header Cookie $http_cookie;',
               '    proxy_set_header Origin $http_origin;']
        if stream:
            lines+=['    proxy_buffering off;', '    proxy_request_buffering off;',
                    '    proxy_cache off;', '    gzip off;']
        return '\n'.join(lines+['}'])+'\n'
    return (location('= /visual',visual)+location('^~ /visual/',visual)
            +location('^~ /api/v1/',base_browser,stream=True))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('configuration')
    a=p.parse_args()
    with open(a.configuration,encoding='utf-8') as f:
        result=render(json.load(f))
    print(json.dumps(result,sort_keys=True))
