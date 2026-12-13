"""Persistent native source worker lifecycle in a disconnected protected fixture."""
import asyncio
from collections import deque
from contextlib import asynccontextmanager,nullcontext
from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import sys
from threading import Event
from uuid import uuid4

import httpx

from .browser_listener import browser_listener
from .capture_batch import run_next
from .pg_launch_readiness import mounted_connections
from .pg_sealed_profile import PACKAGE
from .pg_stock_intake_review import ProtectedPGAttributedReview,_sql,make_bound_review
from .pg_scoped_update_review_worker import ScopedUpdateReviewWorker
from .portable_runtime import Settings


def ready_round_robin(pending, active, budget):
    """Scan at most one full lap and resume after the last considered entry."""
    for _ in range(len(pending)):
        if budget <= 0:
            return
        item = pending[0]
        pending.rotate(-1)
        if item not in active:
            yield item
            budget -= 1


class SourceScheduler:
    """All request handlers remain enqueue-only. One independent resident loop."""
    def __init__(self,workers):
        if not workers or any(type(w) not in (ProtectedPGAttributedReview,ScopedUpdateReviewWorker) for w in workers):
            raise ValueError('exact private scheduler worker set required')
        self.workers=tuple(workers)
        self.pending=deque(self.workers)
        self.active={}
        self.completed=0
        self.activity=asyncio.Event()
        self.stop=Event()

    def controls(self):
        w=self.workers[0]
        row=_sql(w.capture_connect,f'SELECT * FROM {w.schema}.read_current_source_scheduler()')
        if row is None:raise ValueError('current source scheduler authority unavailable')
        return row

    async def serve(self):
        try:
            while not self.stop.is_set():
                for w,t in list(self.active.items()):
                    if t.done():
                        self.completed+=int(t.result());del self.active[w]
                paused,cap,held=await asyncio.to_thread(self.controls)
                if not paused:
                    # Count foreign leases too; reserve room for local steps not yet
                    # reflected in SQL. The SQL slot claim is still authoritative.
                    budget=max(0,cap-held-len(self.active))
                    for w in ready_round_robin(self.pending,self.active,budget):
                        self.active[w]=asyncio.create_task(asyncio.to_thread(
                            run_next,None,None,self.stop.is_set,_private_pg_review=w))
                try:
                    await asyncio.wait_for(self.activity.wait(),timeout=.08)
                except TimeoutError:
                    pass
                self.activity.clear()
        finally:
            pending=list(self.active.values())
            if pending:
                self.completed+=sum(await asyncio.gather(*pending))
            self.active.clear()

    @asynccontextmanager
    async def lifespan(self):
        if self.stop.is_set() or self.active:raise ValueError('scheduler cannot be restarted in place')
        task=asyncio.create_task(self.serve())
        try:
            yield task
        finally:
            self.stop.set()
            self.activity.set()
            await task


async def proof():
    if sys.argv[1:]!=['--disconnected-source-scheduler-review']:
        raise SystemExit('protected disconnected source scheduler proof required')
    pre=Settings.load(os.environ,storage_preflight=True)
    if (pre.get('review_only'),pre.get('normal_product_admission'),pre.get('migration_version'))!=(True,False,72):
        raise ValueError('protected sealed PG70 source scheduler required')
    tools=PACKAGE/'tools/assertion-memory-hosted-mcp'
    sys.path.insert(0,str(tools))
    relay=importlib.import_module('vm_relay')
    if Path(relay.__file__).resolve()!=tools/'vm_relay.py':
        raise ValueError('expected exact stock relay module')
    cfg=json.loads(Path(os.environ['ASSERTION_RUNTIME_CONFIG']).read_text()); schema=cfg['storage']['postgres']['schema']
    pg=mounted_connections('test')
    identity=(os.environ['ASSERTION_RUNTIME_RELEASE'],os.environ['ASSERTION_RUNTIME_GENERATION'])
    bearer=sha256(b'pg70-disconnected-synthetic-driver-key').hexdigest()
    sides=('first','second','revoked')
    scope='pg70-owner'
    scopes=frozenset(('pg70-'+part,scope) for part in sides)
    rr=make_bound_review(relay,stage='test',schema=schema,issuer=pg['capture_issuer'],exact_scope=scopes,
                         identity=identity,machine_resolver=lambda:(sha256(bearer.encode()).hexdigest(),))
    paused_in_provider=Event()
    permit_provider=Event()
    stages={part:[] for part in sides}
    def key(part):return sha256(('pg70-native-'+part).encode()).hexdigest()
    class ScriptedCycle:
        def __init__(self,part):self.part=part
        def construct(self,packet):
            records=next(iter(json.loads(packet.payload)['slots'].values()))
            assert [(r['origin']['role'],r['origin']['actor']) for r in records]==[('user','Vlad fixture'),('assistant','assistant:fixture')]
            stages[self.part].append('construct')
            if self.part=='first':
                paused_in_provider.set()
                if not permit_provider.wait(timeout=20):raise RuntimeError('fixture did not release exact in-flight provider')
            return dict(thoughts=[dict(text='The kettle is green.',question=None,support_fragments=[0]),
                                  dict(text='The stool is blue.',question=None,support_fragments=[2,1])],needs_detail=None)
        def verify(self,_packet,offered,**_):
            assert [i for i,_ in offered]==[0,1]
            stages[self.part].append('verify')
            return ()
        def source_coverage(self,_packet,_accepted,options):
            assert list(options)==[0,1,2]
            stages[self.part].append('coverage')
            return []
    scheduler=SourceScheduler(tuple(ProtectedPGAttributedReview(schema,pg['capture'],
                   lambda part=part:nullcontext(ScriptedCycle(part)),'pg70-'+part,scope) for part in sides))
    def bounds():
        return _sql(pg['owner'],f'SELECT * FROM {schema}.read_private_owner_parallelism()')
    def resize(n):
        q,_,k,rev=bounds()
        changed=_sql(pg['owner'],f'SELECT * FROM {schema}.set_private_owner_parallelism(%s,%s,%s,%s,%s)',
                     (q,n,k,rev,uuid4().hex))
        assert changed[:3]==(q,n,k)
    def pause(now):
        _,prior=_sql(pg['owner'],f'SELECT * FROM {schema}.read_private_owner_pause()')
        actual=_sql(pg['owner'],f'SELECT * FROM {schema}.set_private_owner_pause(%s,%s,%s)',
                    (now,prior,uuid4().hex))
        assert actual[0] is now
    def terminal(part):
        return _sql(pg['capture'],f'SELECT * FROM {schema}.scoped_attributed_terminal_receipt(%s,%s,%s)',
                    (key(part),'pg70-'+part,scope),fetchall=True)
    async def wait_for(predicate):
        async with asyncio.timeout(12):
            while not await asyncio.to_thread(predicate):await asyncio.sleep(.04)
    assert bounds()[:3]==(50,50,50)
    # Existing historical proof owns some unrelated dispatch leases. Do not touch them.
    _,_,previously_held=scheduler.controls()
    small_cap=previously_held+1
    resize(small_cap)
    async with browser_listener(rr,cfg['private_port']):
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{cfg['private_port']}",trust_env=False) as c:
            async def ask(op,args,expected=None):
                payload=dict(request_id=str(uuid4()),operation=op,arguments=args)
                if expected:payload['expected']=expected
                return await c.post('/memory-api-test',json=payload,headers={'Authorization':'Bearer '+bearer})
            catalog=(await ask('catalog',{})).json()
            expected={k:catalog[k] for k in ('release','generation','catalog_sha256')}
            for part in sides:
                messages=[dict(session_id='pg70-'+part,scope=scope,message_id=f'pg70-{part}-{i}',
                    actor_id=actor,role=role,text=body,source='capture://pg70/'+role,position=i+1,
                    source_message_at=f'2033-04-10T13:40:0{i}+03:00',timezone='Europe/Moscow',
                    delivery=dict(stream_id='pg70-stream-'+part,epoch='pg70-epoch',seq=i+1))
                    for i,(actor,role,body) in enumerate([('Vlad fixture','user','The kettle is green.\nThe stool is blue.'),
                                                         ('assistant:fixture','assistant','The stool is blue.')])]
                response=await ask('memory_capture_batch',dict(batch_id=key(part),messages=messages),expected)
                assert response.status_code==200,response.text
                assert [v['delivery']['acked_through'] for v in response.json()['result']['receipts']]==[1,2]
            try:
                async with scheduler.lifespan() as resident:
                    assert await asyncio.to_thread(paused_in_provider.wait,10)
                    assert scheduler.controls()==(False,small_cap,previously_held+1)
                    assert not stages['second'] and not stages['revoked']
                    await asyncio.to_thread(pause,True)
                    assert scheduler.controls()==(True,small_cap,previously_held+1)
                    # Fixture separately revokes the last native attribution while this same resident is paused.
                    await wait_for(lambda: _sql(pg['capture'],f'SELECT {schema}.next_current_attributed_session(%s,%s)',
                                                ('pg70-revoked',scope))==(None,))
                    permit_provider.set()
                    await wait_for(lambda:len(terminal('first'))==2)
                    assert (await asyncio.to_thread(scheduler.controls))==(True,small_cap,previously_held)
                    assert not terminal('second') and not stages['second']
                    await asyncio.to_thread(resize,51)
                    assert scheduler.controls()==(True,51,previously_held)
                    await asyncio.to_thread(pause,False)
                    await wait_for(lambda:len(terminal('second'))==2)
                    assert stages['first']==stages['second']==['construct','verify','coverage']
                    assert not stages['revoked'] and not terminal('revoked')
                    assert not resident.done()
                assert scheduler.completed==2 and not scheduler.active
            finally:
                permit_provider.set()
                if scheduler.controls()[0]:await asyncio.to_thread(pause,False)
                await asyncio.to_thread(resize,50)
    assert (await asyncio.to_thread(scheduler.controls))==(False,50,previously_held)
    print(json.dumps(dict(stage='test',scheduler_processes=1,source_batches_completed=2,terminal_members=4,
                initial_limits=[50,50,50],live_source_limit=51,unrelated_slots_preserved=previously_held,restarted=False,paused_drained=1,revoked_attempts=0)))
