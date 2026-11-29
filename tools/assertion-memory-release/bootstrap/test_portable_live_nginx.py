"""Disposable browser protocol check with real nginx and the actual installed pair.
Inputs are local *verified package directories* and exact #437 renderer source.
No production config, deployment permissions, release secret or writes to those dirs.
"""
import argparse
import contextlib
import json
import os
from pathlib import Path
import runpy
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


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('base','visual','renderer'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--lane',required=True,choices=('test','prod'))
    args=parser.parse_args()
    ng=shutil.which('nginx')
    if not ng:
        parser.exit(77,'not run: nginx required (normal Ubuntu runner: apt install nginx)\n')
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
        commands=[
            ([ng,'-p',tmp,'-c',str(conf),'-g','daemon off;'],work,{}),
            ([str(base/'venv/bin/python'),'-B','-m','prototypes.assertion_memory.portable_runtime'],base,
             dict(ASSERTION_RUNTIME_CONFIG=str(config),ASSERTION_RUNTIME_PRIVATE_TOKEN=str(uuid.uuid4()),
                  ASSERTION_RUNTIME_OWNER_PASSWORD=password,ASSERTION_RUNTIME_RELEASE='assertion-memory-v98.0.0',
                  ASSERTION_RUNTIME_GENERATION='a'*64)),
            ([sys.executable,'-B',str(visual/'asset-origin.py')],visual,
             dict(MEMORY_VISUAL_STAGE=args.lane,MEMORY_VISUAL_PORT=str(vp),MEMORY_VISUAL_STATE_ROOT=str(visual))),
        ]
        with contextlib.ExitStack() as cleanup:
            procs=[]
            for n,(argv,cwd,confenv) in enumerate(commands):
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
                def receive(params):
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
                            elif line.startswith('data: ') and event=='caught-up':
                                return kinds,json.loads(line[6:]),hello_ms
                    raise AssertionError('owner stream ended without caught-up')
                cold,stamp,cold_ms=receive({'wire':'graph-v1'})
                assert cold[0]=='hello' and 'snapshot-start' in cold and 'snapshot-end' in cold
                warm,recovered,warm_ms=receive(dict(wire='graph-v1',epoch=stamp['epoch'],
                                                    revision=stamp['revision'],after=stamp['cursor']))
                assert warm==['hello','caught-up'] and recovered==stamp
                assert cold_ms is not None and warm_ms is not None
                print(json.dumps(dict(lane=args.lane,nginx=True,cold_hello_ms=cold_ms,warm_hello_ms=warm_ms,
                                      full_baseline=True,reconnected_same_cursor=True)))

if __name__=='__main__':
    main()
