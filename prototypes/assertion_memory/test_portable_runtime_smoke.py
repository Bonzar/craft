import json, os, pathlib, socket, subprocess, sys, tempfile, time, uuid
import httpx

def ports():
    with socket.socket() as a, socket.socket() as b:
        a.bind(('127.0.0.1',0)); b.bind(('127.0.0.1',0))
        return a.getsockname()[1], b.getsockname()[1]

def run(root, lane):
    browser, private = ports()
    origin = 'https://'+lane+'.example'
    state = root/lane
    cfg = root/(lane+'.json')
    config = dict(stage=lane,state_directory=str(state),public_origin=origin,
                  browser_port=browser,private_port=private,service={'provider':'none'})
    token=str(uuid.uuid4())
    env=os.environ | dict(ASSERTION_RUNTIME_CONFIG=str(cfg),ASSERTION_RUNTIME_RELEASE='assertion-memory-v9.0.0',
       ASSERTION_RUNTIME_GENERATION='a'*64,ASSERTION_RUNTIME_PRIVATE_TOKEN=token)
    if lane == 'test':
        from .portable_runtime import Settings
        state.mkdir(mode=0o700)
        path = state/'mcp-token'
        token = 'fictional-file-backed-bearer-not-a-uuid'
        path.write_text(token+'\n')
        path.chmod(0o600)
        config['private_token_file'] = str(path)
        cfg.write_text(json.dumps(config))
        try:
            Settings.load(env)
        except ValueError:
            pass
        else:
            raise AssertionError('dual credential sources accepted')
        env.pop('ASSERTION_RUNTIME_PRIVATE_TOKEN')
        cfg.write_text(json.dumps(config | {'private_token_file':str(root/'foreign-token')}))
        try:
            Settings.load(env)
        except ValueError:
            pass
        else:
            raise AssertionError('foreign token reference accepted')
    cfg.write_text(json.dumps(config))
    password='fictional-pass-'+lane
    browser_url=f'http://127.0.0.1:{browser}'
    private_url=f'http://127.0.0.1:{private}'
    h={'Origin':origin}
    method={'jsonrpc':'2.0','id':1,'method':'tools/list','params':{}}
    headers={'Accept':'application/json, text/event-stream','mcp-protocol-version':'2025-11-25'}
    for first in (True,False):
        proc=subprocess.Popen([sys.executable,'-m','prototypes.assertion_memory.portable_runtime'],
             env=env | (dict(ASSERTION_RUNTIME_OWNER_PASSWORD=password) if first else {}))
        try:
            with httpx.Client(timeout=3,trust_env=False) as c:
                for _ in range(100):
                    if proc.poll() is not None: raise RuntimeError(f'exited {proc.returncode}')
                    try:
                        if c.get(browser_url+'/api/v1/health').status_code==200: break
                    except httpx.ConnectError: pass
                    time.sleep(.1)
                assert c.get(browser_url+'/api/v1/graph').status_code==401
                r=c.post(browser_url+'/api/v1/session',headers=h,json={'password':password})
                assert r.status_code==200, r.text
                cookie=r.cookies['gv_session']
                same=h|{'Cookie':'gv_session='+cookie,'Sec-Fetch-Site':'same-origin'}
                control=browser_url+'/api/v1/processing/sessions'
                wanted=dict(questions=50,utterances=50,links=50)
                request={'format':'parallelism-v1'}
                assert c.post(control+'/prepare',headers=h,json=request).status_code==401
                prepare=c.post(control+'/prepare',headers=same,json=request)
                assert prepare.status_code==200,prepare.text
                receipt=prepare.json()
                changed=dict(questions=61,utterances=17,links=93)
                assert receipt['stage']==lane and receipt['maximums'] is None
                assert receipt['limits']==(wanted if first else changed)
                payload={'stage':lane,'expected_revision':receipt['revision'],'limits':changed}
                auth=same|{'X-CSRF-Token':receipt['csrf_token']}
                assert c.put(control,headers=same,json=payload).status_code==403
                assert c.put(control,headers=auth,json=payload|{'limits':wanted|{'links':0}}).status_code==400
                assert c.put(control,headers=auth,json=payload|{'stage':'test' if lane=='prod' else 'prod'}).status_code==409
                other=c.post(browser_url+'/api/v1/session',headers=h,json={'password':password})
                assert other.status_code==200 and other.cookies['gv_session']!=cookie
                wrong=auth|{'Cookie':'gv_session='+other.cookies['gv_session']}
                assert c.put(control,headers=wrong,json=payload).status_code==403
                saved=c.put(control,headers=auth,json=payload)
                assert saved.status_code==200 and saved.json()['limits']==changed and saved.json()['maximums'] is None,saved.text
                assert c.get(browser_url+'/api/v1/capabilities',headers=same).json()['owner_graph_poll_v1']
                for _ in range(20):
                    r=c.get(browser_url+'/api/v1/graph',headers=same)
                    if r.status_code!=202:break
                    time.sleep(.2)
                assert r.status_code==200, r.text
                graph=r.json()
                poll={'wire':'graph-v1','delivery':'poll','epoch':graph['owner_live_epoch'],
                      'revision':graph['revision'],'after':'0'}
                r=c.get(browser_url+'/api/v1/events',params=poll,headers=same)
                assert r.status_code==200 and r.json()['hello']['protocol']=='graph-v1', r.text
                assert c.get(browser_url+'/api/v1/events',params=poll,
                    headers=same|{'Origin':'https://other.example'}).status_code==403
                r=c.get(browser_url+'/api/v1/capabilities',headers=same,params={'queue_status':'1'})
                assert r.status_code==200, r.text
                assert c.post(private_url+'/memory/mcp',headers=headers,json=method).status_code==401
                r=c.post(private_url+'/memory/mcp',headers=headers|{'Authorization':'Bearer '+token},json=method)
                assert r.status_code==200, r.text
                assert 'memory_status' in r.text
                assert (state/'memory.sqlite3').is_file()
        finally:
            proc.terminate()
            proc.wait(timeout=10)
        print(lane,'fresh' if first else 'restart','owner+graph+poll capability+queue+private MCP passed',flush=True)

if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        for lane in ('test', 'prod'):
            run(pathlib.Path(tmp), lane)
