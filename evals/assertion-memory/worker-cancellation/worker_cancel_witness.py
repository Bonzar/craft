"""Offline exact transport+stock worker+stock Manager fixture, no provider network."""
import asyncio
import fcntl
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory

import gateway
from websockets.asyncio.server import unix_serve
from prototypes.assertion_memory.capture_batch import authorized_machine_batch,capture
from prototypes.assertion_memory.mcp_server import ServiceConfig,run_worker
from prototypes.assertion_memory.storage import MemoryStore

WORK='/fixture/base-test'
SESSION='00000000-0000-0000-0000-000000000001'
BEFORE='The greenhouse door is green.'
AFTER='The oven heats the loaf.'
CANCELLED='a'*64
FRESH='b'*64

def config(root):
    return ServiceConfig(db=str(root/'db'),provider='codex',model='gpt-6.2-sol',
        reasoning_effort='low',timeout=None,worker_idle_seconds=.15,
        capture_app_server_roles=True,capture_app_server_socket=str(root/'front'),
        capture_app_server_workdir=WORK,_deployment_stage='test',
        source_workers=1)

def enqueue(root, key, statement, n):
    cfg=config(root)
    with MemoryStore(cfg.db) as store:
        svc=cfg.service(store)
        stream=svc.ingest_register('fixture-supplier',SESSION)
        with authorized_machine_batch():
            raw=capture(svc,key,[dict(session_id=SESSION,message_id='message-'+str(n),
                actor_id='fixture-author',role='user',scope='own',position=n,text=statement,
                source='fixture://native-cancellation/'+str(n),delivery={
                    'stream_id':stream['stream_id'],'epoch':stream['epoch'],'seq':n})])
        return raw['receipts'][0]['event']['id']

def shape(root):
    with MemoryStore(config(root).db) as store:
        svc=config(root).service(store)
        with store.transaction() as db:
            rows=[tuple(r) for r in db.execute('SELECT batch_id,state,error_code FROM memory_capture_batches ORDER BY rowid')]
            jobs=[tuple(r) for r in db.execute('SELECT event_id,status,attempts,lease_token,lease_until FROM memory_capture_jobs ORDER BY rowid')]
            raw=[tuple(r) for r in db.execute('SELECT id,prompt FROM memory_raw_events ORDER BY rowid')]
        return rows,jobs,raw,svc.thoughts.list_thoughts(include_ineligible=True)

def clean_lock(root):
    with open(config(root).db+'.worker.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)

async def main():
    with TemporaryDirectory(dir='/tmp') as directory:
        root=Path(directory).resolve()
        mode='cancel'
        ack=asyncio.Event()
        disconnected=asyncio.Event()
        calls=[]
        failures=[]
        seq=0
        async def provider(ws):
            nonlocal seq
            seq+=1
            thread='t'+str(seq)
            turn_number=0
            try:
                async for raw in ws:
                    f=json.loads(raw)
                    method=f['method']
                    if method=='initialized':
                        continue
                    if method=='initialize':
                        answer={'userAgent':'synthetic/'+gateway.VERSION}
                    elif method=='thread/start':
                        answer={'thread':{'id':thread,'ephemeral':True},'sandbox':{'type':'readOnly','networkAccess':False},
                            'approvalPolicy':'never','cwd':WORK,'model':'gpt-6.2-sol','modelProvider':'openai',
                            'reasoningEffort':'low','instructionSources':[]}
                    elif method=='mcpServerStatus/list':
                        answer={'data':[],'nextCursor':None}
                    else:
                        assert method=='turn/start'
                        turn_number+=1
                        turn=thread+'-turn'+str(turn_number)
                        request=json.loads(f['params']['input'][0]['text'])
                        op=request['operation']
                        calls.append((mode,op))
                        await ws.send(json.dumps(gateway.result(f['id'],{'turn':{'id':turn}})))
                        if mode=='cancel':
                            assert op=='construct'
                            ack.set()
                            await ws.wait_closed()
                            disconnected.set()
                            return
                        if op=='construct':
                            fragments=[frag['option'] for rows in request['snapshot']['slots'].values() for row in rows
                                if row['role']=='source' for frag in row['fragments'] if frag['text']==AFTER]
                            assert len(fragments)==1
                            final={'thoughts':[{'text':AFTER,'question':None,'support_fragments':fragments}],
                                   'needs_detail':None}
                            if 'comparison_refs' in f['params']['outputSchema']['properties']:
                                final['comparison_refs']=[]
                        elif op=='verify':
                            final={'accepted':[x[0] for x in request['offered']],'objections':[]}
                        elif op=='source_coverage':
                            final={'omissions':[]}
                        elif op=='assertion_choice_proposal':
                            assert request['draft']['text']==AFTER
                            final={'action':'new','candidate':None,'causes':[x['option'] for x in request['verified_sources']]}
                        elif op=='assertion_choice_verdict':
                            assert request['proposal']['mechanical']['ready_to_write']
                            final={'verdict':{'decision':'yes'}}
                        elif op=='followup_draft':
                            final={'groups':[{'slot':i,'questions':[]} for i,_ in enumerate(request['thoughts'])]}
                        elif op=='followup_verify':
                            final={'edits':[]}
                        else:
                            raise AssertionError(op)
                        await ws.send(json.dumps(gateway.message('turn/completed',{'threadId':thread,'turn':{
                            'id':turn,'status':'completed','items':[{'id':'final','type':'agentMessage',
                            'phase':'final_answer','text':json.dumps(final)}]}})))
                        continue
                    await ws.send(json.dumps(gateway.result(f['id'],answer)))
            except Exception as exc:
                failures.append(repr(exc))
                await ws.close()

        upstream=root/'upstream'
        async with unix_serve(provider,str(upstream)):
            upstream.chmod(0o600)
            async with unix_serve(lambda ws:gateway._serve_session(ws,gateway.handler,str(upstream),WORK,deadline=.6),str(root/'front')):
                (root/'front').chmod(0o600)
                first=enqueue(root,CANCELLED,BEFORE,1)
                worker=await asyncio.create_subprocess_exec(sys.executable,'-B',__file__,str(root))
                try:
                    await asyncio.wait_for(ack.wait(),8)
                    await asyncio.sleep(.75)
                    assert not disconnected.is_set() and worker.returncode is None
                    rows,jobs,raw,heads=shape(root)
                    assert rows==[(CANCELLED,'dispatching',None)] and jobs[0][1]=='running' and not heads
                    worker.send_signal(signal.SIGUSR1)
                    await asyncio.wait_for(disconnected.wait(),4)
                    assert await asyncio.wait_for(worker.wait(),5)==0
                finally:
                    if worker.returncode is None:
                        worker.kill()
                        await worker.wait()
                clean_lock(root)
                rows,jobs,raw,heads=shape(root)
                assert rows==[(CANCELLED,'blocked','batch_source_terminal_unconfirmed')],rows
                assert jobs==[(first,'failed',0,None,None)] and raw==[(first,BEFORE)] and not heads,(jobs,raw,heads)
                print('cancelled ACK closed upstream; no thought; raw retained; dispatch fenced; lock released',flush=True)
                mode='fresh'
                second=enqueue(root,FRESH,AFTER,2)
                worker=await asyncio.create_subprocess_exec(sys.executable,'-B',__file__,str(root))
                try:
                    for _ in range(120):
                        if shape(root)[0][-1]==(FRESH,'completed',None):
                            break
                        if worker.returncode is not None:
                            break
                        await asyncio.sleep(.08)
                    assert shape(root)[0][-1]==(FRESH,'completed',None),(shape(root),calls,failures)
                    if worker.returncode is None:
                        worker.send_signal(signal.SIGTERM)
                    assert await asyncio.wait_for(worker.wait(),8)==0
                finally:
                    if worker.returncode is None:
                        worker.kill()
                        await worker.wait()
                clean_lock(root)
                rows,jobs,raw,heads=shape(root)
                assert rows[-1]==(FRESH,'completed',None), (rows,calls,failures)
                assert jobs[-1]==(second,'completed',1,None,None),jobs
                assert raw==[(first,BEFORE),(second,AFTER)] and len(heads)==1 and heads[0].text==AFTER
                sources=heads[0].bases
                assert heads[0].version==1
                with MemoryStore(config(root).db) as verified:
                    with verified.transaction() as db:
                        assert db.execute('SELECT count(*) FROM memory_thought_versions').fetchone()[0]==1
                        assert [tuple(r) for r in db.execute('SELECT e.id,e.actor,e.source,p.position '
                            'FROM memory_raw_events e JOIN memory_event_positions p ON e.id=p.event_id ORDER BY p.position')]==[
                            (first,'fixture-author','fixture://native-cancellation/1',1),
                            (second,'fixture-author','fixture://native-cancellation/2',2)]
                assert len(sources)==1 and sources[0]['event_id']==second,sources
                assert [operation for phase,operation in calls if phase=='cancel']==['construct']
                assert not failures,failures
                print('fresh stock worker completed next batch, exact new evidence and no replay/duplicate',flush=True)
if __name__ == '__main__':
    if len(sys.argv)==2:
        run_worker(config(Path(sys.argv[1])))
    else:
        asyncio.run(main())
