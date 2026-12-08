"""Private Portainer CE GitOps setup on the existing manager namespace."""
import http.client
import json
import os
import re
import socket
import ssl
import sys

from advance import no_duplicates
from bootstrap import configure, require

CONFIG = '/run/craft-manager.json'
CA = '/var/lib/craft-manager/tls/ca'
HOST = 'portainer.craft.internal'
PORT = 9443
DEFAULT_API_TIMEOUT = 45
STACK_REPOSITORY_CREATE_TIMEOUT = 900
STACK_REPOSITORY_CREATE = '/stacks/create/standalone/repository'


def invoke(cfg, ca):
    if 'test' not in cfg and 'prod' not in cfg:
        print('Manager ready; TEST GitOps not configured', flush=True)
        return
    context = ssl.create_default_context(cafile=ca)

    def call(method, path, body=None, token=None):
        # The repository-create response waits for Portainer's synchronous
        # Git clone; other admin API calls keep the shorter socket deadline.
        timeout = (STACK_REPOSITORY_CREATE_TIMEOUT
                   if method == 'POST' and path.partition('?')[0] == STACK_REPOSITORY_CREATE
                   else DEFAULT_API_TIMEOUT)
        conn = http.client.HTTPSConnection(HOST, PORT, context=context, timeout=timeout)
        # TLS still verifies the configured manager hostname, but only
        # the private loopback socket is dialed. No proxy or redirects.
        conn._create_connection = lambda _addr, timeout, src: socket.create_connection(
            ('127.0.0.1', PORT), timeout, src)
        headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
        if token is not None:
            headers['Authorization'] = 'Bearer ' + token
        try:
            conn.request(method, '/api' + path,
                         body=None if body is None else json.dumps(body).encode(),
                         headers=headers)
            response = conn.getresponse()
            require(200 <= response.status < 300)
            raw = response.read(524289)
            require(len(raw) <= 524288)
            return json.loads(raw, object_pairs_hook=no_duplicates)
        finally:
            conn.close()

    token = call('POST', '/auth', {'Username': 'admin', 'Password': cfg['admin_password']})['jwt']
    require(isinstance(token, str) and re.fullmatch(r'[A-Za-z0-9._-]{12,8192}', token))
    transport = lambda *args: call(*args, token=token)
    if 'prod' in cfg:
        require('prod_lane' in cfg and os.environ.get('CRAFT_MANAGER_PROD_OPT_IN') == '1')
        report = configure(transport, cfg.get('test'), prod=cfg['prod'])
    else:
        report = configure(transport, cfg['test'])
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    try:
        with open(CONFIG) as cfg:
            invoke(json.load(cfg, object_pairs_hook=no_duplicates), CA)
    except Exception as exc:
        # Keep server bodies, tokens, credentials and env values out of logs.
        sys.exit('Manager TEST GitOps stopped: ' + type(exc).__name__)
