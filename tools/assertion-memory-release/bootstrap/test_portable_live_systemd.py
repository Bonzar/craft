"""Disposable browser protocol check with real nginx and the actual installed pair.
Inputs are local *verified package directories* and exact #437 renderer source.
No production config, deployment permissions, release secret or writes to those dirs.
"""
import argparse
import base64
import hashlib
import contextlib
import json
import os
from pathlib import Path
import runpy
import pwd
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import uuid

import httpx


def ports():
    with contextlib.ExitStack() as sockets:
        bound = [sockets.enter_context(socket.socket()) for _ in range(4)]
        for s in bound:
            s.bind(('127.0.0.1',0))
        return [s.getsockname()[1] for s in bound]


def system_service(stack, unit, argv, cwd, values, work):
    """Install only synthetic transient CI unit; launches unprivileged."""
    ctl='/usr/bin/systemctl'
    path=Path('/run/systemd/system')/unit
    if os.path.lexists(path):
        raise RuntimeError('fixture unit already exists')
    env_file=work/(unit+'.env')
    env_file.write_text(''.join(f'{k}={shlex.quote(v)}\n' for k,v in values.items()))
    env_file.chmod(0o600)
    body=work/unit
    user=pwd.getpwuid(os.getuid()).pw_name
    if not all(Path(v).is_absolute() and ' ' not in str(v) and '%' not in str(v) for v in (cwd,argv[0],env_file)):
        raise ValueError('unexpected fixture path')
    if any(' ' in v or '%' in v for v in argv):
        raise ValueError('unexpected unit arguments')
    body.write_text(f'[Service]\nUser={user}\nWorkingDirectory={cwd}\n'
                    f'EnvironmentFile={env_file}\nExecStart={" ".join(argv)}\n'
                    'KillMode=control-group\nTimeoutStopSec=15s\nNoNewPrivileges=yes\n')
    def admin(*parts,check=True):
        return subprocess.run(('/usr/bin/sudo','-n','--',*parts),timeout=20,check=check)
    def stop():
        admin(ctl,'stop',unit,check=False)
        admin('/usr/bin/rm','-f',str(path))
        admin(ctl,'daemon-reload')
    admin('/usr/bin/install','-m','0644',str(body),str(path))
    stack.callback(stop)
    admin(ctl,'daemon-reload')
    admin(ctl,'start',unit)
    return lambda:admin(ctl,'restart',unit)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('base','visual','renderer'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--lane',required=True,choices=('test','prod'))
    args=parser.parse_args()
    ng=shutil.which('nginx')
    if not ng:
        parser.exit(77,'not run: nginx required (normal Ubuntu runner: apt install nginx)\n')
    if (os.environ.get('GITHUB_ACTIONS')!='true' or
            os.environ.get('RUNNER_ENVIRONMENT')!='github-hosted' or
            os.environ.get('RUNNER_OS')!='Linux' or os.geteuid()==0):
        parser.error('requires a disposable GitHub-hosted Linux runner')
    bp,mp,vp,edge=ports()
    # Candidate artifacts are never modified. All credentials below are disposable.
    with TemporaryDirectory(prefix='portable-live-nginx-') as tmp:
        work=Path(tmp)
        origin='https://127.0.0.1:'+str(edge)
        crt=work/'cert.pem'; pem=work/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes',
                        '-days','1','-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1',
                        '-keyout',str(pem),'-out',str(crt)],check=True,
                        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        renderer=runpy.run_path(str(args.renderer.resolve(strict=True)))['nginx_locations']
        # Only test-local TLS listener/envelope; route directives are exact renderer output.
        conf=work/'nginx.conf'
        conf.write_text(f"""pid {work}/nginx.pid;
error_log stderr;
events {{}}
http {{
  access_log off;
  client_body_temp_path {work}/client;
  proxy_temp_path {work}/proxy;
  fastcgi_temp_path {work}/fastcgi;
  uwsgi_temp_path {work}/uwsgi;
  scgi_temp_path {work}/scgi;
  server {{
    listen 127.0.0.1:{edge} ssl;
    server_name 127.0.0.1;
    ssl_certificate {crt};
    ssl_certificate_key {pem};
{renderer(bp,vp)}    location / {{ return 404; }}
  }}
}}
""")
        base=args.base.resolve(strict=True); visual=args.visual.resolve(strict=True)
        config=work/'base.json'
        config.write_text(json.dumps(dict(stage=args.lane,state_directory=str(work/'db'),
                         public_origin=origin,browser_port=bp,private_port=mp,service={'provider':'none'})))
        password=uuid.uuid4().hex
        token=str(uuid.uuid4())
        commands=[
            ([ng,'-p',tmp,'-c',str(conf),'-g','daemon off;'],work,{}),
            ([str(base/'venv/bin/python'),'-B','-m','prototypes.assertion_memory.portable_runtime'],base,
             dict(ASSERTION_RUNTIME_CONFIG=str(config),ASSERTION_RUNTIME_PRIVATE_TOKEN=token,
                  ASSERTION_RUNTIME_OWNER_PASSWORD=password,ASSERTION_RUNTIME_RELEASE=os.environ.get('FIXTURE_BASE_TAG','assertion-memory-v98.0.0'),
                  ASSERTION_RUNTIME_GENERATION=os.environ.get('FIXTURE_BASE_SHA','a'*64))),
            ([sys.executable,'-B',str(visual/'asset-origin.py')],visual,
             dict(MEMORY_VISUAL_STAGE=args.lane,MEMORY_VISUAL_PORT=str(vp),MEMORY_VISUAL_STATE_ROOT=str(visual))),
        ]
        with contextlib.ExitStack() as cleanup:
            procs=[]
            restarts=[]
            for n,(argv,cwd,confenv) in enumerate(commands):
                if n:
                    restarts.append(system_service(cleanup,f'portable-ci-{n}.service',argv,cwd,confenv,work))
                    continue
                log=cleanup.enter_context((work/f'{n}.log').open('w+'))
                p=subprocess.Popen(argv,cwd=cwd,env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8',**confenv},
                                   stdout=log,stderr=log)
                procs.append((p,log))
                def stop(p=p):
                    if p.poll() is None:p.terminate()
                    try:p.wait(timeout=10)
                    except subprocess.TimeoutExpired:p.kill();p.wait()
                cleanup.callback(stop)
            tls=ssl.create_default_context(cafile=crt)
            with httpx.Client(base_url=origin,verify=tls,trust_env=False,timeout=6) as browser:
                for _ in range(100):
                    if any(p.poll() is not None for p,_ in procs):
                        for _,log in procs:log.seek(0);print(log.read()[-1200:],file=sys.stderr)
                        raise AssertionError('paired child exited')
                    try:
                        if browser.get('/api/v1/health').status_code==200 and browser.get('/visual/').status_code==200:
                            break
                    except httpx.HTTPError:pass
                    time.sleep(.1)
                else:raise AssertionError('local pair did not start through rendered edge')
                assert browser.get('/visual').status_code==200
                assert browser.get('/api/v1/graph').status_code==401
                assert browser.post('/api/v1/session',headers={'Origin':origin},
                                    json={'password':password}).status_code==200
                assert browser.get('/api/v1/capabilities').json()['owner_live_graph_v1']
                def receive(params, *, resets=None):
                    started=time.monotonic(); event=None;kinds=[];hello_ms=None
                    with browser.stream('GET','/api/v1/events',params=params,headers={
                        'Accept':'text/event-stream','Sec-Fetch-Site':'same-origin'}) as r:
                        assert r.status_code==200 and r.headers['content-type'].startswith('text/event-stream')
                        for line in r.iter_lines():
                            if line.startswith('event: '):
                                event=line[7:];kinds.append(event)
                            elif line.startswith('data: ') and event=='hello':
                                assert json.loads(line[6:])['protocol']=='graph-v1'
                                hello_ms=round((time.monotonic()-started)*1000)
                            elif line.startswith('data: ') and event=='reset' and resets is not None:
                                resets.append(json.loads(line[6:]))
                            elif line.startswith('data: ') and event=='caught-up':
                                return kinds,json.loads(line[6:]),hello_ms
                    raise AssertionError('owner stream ended without caught-up')
                cold,stamp,cold_ms=receive({'wire':'graph-v1'})
                assert cold[0]=='hello' and 'snapshot-start' in cold and 'snapshot-end' in cold
                warm,recovered,warm_ms=receive(dict(wire='graph-v1',epoch=stamp['epoch'],
                                                    revision=stamp['revision'],after=stamp['cursor']))
                assert warm==['hello','caught-up'] and recovered==stamp
                assert cold_ms is not None and warm_ms is not None
                if chrome:=os.environ.get('FIXTURE_CHROME'):
                    public_key=subprocess.check_output(['openssl','x509','-in',str(crt),'-pubkey','-noout'])
                    public_der=subprocess.check_output(['openssl','pkey','-pubin','-outform','DER'],input=public_key)
                    pin=base64.b64encode(hashlib.sha256(public_der).digest()).decode()
                    witness=Path(__file__).with_name('official_fixture_chromium.cjs')
                    subprocess.run(['node',str(witness)],env=os.environ|{'FIXTURE_CERT_PIN':pin,
                        'FIXTURE_ORIGIN':origin,'FIXTURE_OWNER':password,'FIXTURE_CHROME':chrome},
                        check=True,timeout=45)
                def private():
                    with httpx.Client(trust_env=False,timeout=3) as client:
                        url=f'http://127.0.0.1:{mp}/memory/mcp'
                        msg={'jsonrpc':'2.0','id':1,'method':'tools/list','params':{}}
                        h={'Accept':'application/json, text/event-stream',
                           'mcp-protocol-version':'2025-11-25'}
                        assert client.post(url,json=msg,headers=h).status_code==401
                        r=client.post(url,json=msg,headers=h|{'Authorization':'Bearer '+token})
                        assert r.status_code==200 and 'memory_status' in r.text
                private()
                assert browser.get('/api/v1/capabilities',params={'queue_status':'1'}).status_code==200
                database=work/'db/memory.sqlite3'
                before=database.stat()
                for restart in restarts:
                    restart()
                for _ in range(100):
                    try:
                        if browser.get('/api/v1/health').status_code==200 and browser.get('/visual/').status_code==200:
                            break
                    except httpx.HTTPError: pass
                    time.sleep(.1)
                else: raise AssertionError('managed pair did not restart')
                after=database.stat()
                assert (before.st_dev,before.st_ino)==(after.st_dev,after.st_ino)
                assert browser.get('/api/v1/capabilities',params={'queue_status':'1'}).status_code==200
                resets=[]
                kinds,resumed,_=receive(dict(wire='graph-v1',epoch=stamp['epoch'],
                                              revision=stamp['revision'],after=stamp['cursor']),resets=resets)
                # Process-local resume history is not durable. Require an
                # explicit checkpoint reset and rebuilt same-database baseline.
                assert resets==[dict(epoch=stamp['epoch'],reason='checkpoint_expired')], resets
                assert kinds[:2]==['hello','reset'] and 'snapshot-start' in kinds and 'snapshot-end' in kinds, kinds
                assert resumed['epoch']==stamp['epoch']
                stable,new_stamp,_=receive(dict(wire='graph-v1',epoch=resumed['epoch'],
                                                 revision=resumed['revision'],after=resumed['cursor']))
                assert stable==['hello','caught-up'] and new_stamp==resumed, stable
                private()

                print(json.dumps(dict(lane=args.lane,nginx=True,cold_hello_ms=cold_ms,warm_hello_ms=warm_ms,
                                      full_baseline=True,reconnected_same_cursor=True)))

if __name__=='__main__':
    main()
