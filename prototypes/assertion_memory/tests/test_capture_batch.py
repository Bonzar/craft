from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prototypes.assertion_memory.capture_batch import authorized_machine_batch, capture
from prototypes.assertion_memory.mcp_server import ServiceConfig, _eligible_processing_work, run_worker
from prototypes.assertion_memory.storage import MemoryStore


class CaptureBatchTest(unittest.TestCase):
    def setUp(self):
        directory=self.enterContext(TemporaryDirectory())
        self.db=str(Path(directory)/'fixture.sqlite3')
        self.store=self.enterContext(MemoryStore(self.db))
        self.config=ServiceConfig(db=self.db,provider='subprocess',command=('unused',),
            processing_session_ids=[],worker_idle_seconds=.01)
        self.service=self.config.service(self.store)
        self.session='00000000-0000-0000-0000-000000000001'
        self.stream=self.service.ingest_register('fixture-supplier',self.session)
        self.messages=[
            {'session_id':self.session,'message_id':mid,'actor_id':actor,'role':role,
             'text':text,'source':'fixture://generic/'+mid,
             'delivery':{k:self.stream[k] for k in ('stream_id','epoch')}|{'seq':seq}}
            for seq,(mid,actor,role,text) in enumerate([
                ('input','fiction-user','user','The kettle boils water.'),
                ('answer','assistant','assistant','The oven cooks bread.')],1)]
        self.batch_id='b'*64

    def capture(self,messages=None):
        with authorized_machine_batch():
            return capture(self.service,self.batch_id,self.messages if messages is None else messages)

    def status(self):
        with self.store.transaction() as db:
            return db.execute('SELECT state,error_code FROM memory_capture_batches').fetchone()

    def test_atomic_generic_receipt_no_rebundle_and_same_request_replay(self):
        with self.assertRaisesRegex(ValueError,'authenticated machine'):
            capture(self.service,self.batch_id,self.messages)
        invalid=self.messages[:1]+[self.messages[1]|{'role':'invalid'}]
        with self.assertRaises(ValueError):
            self.capture(invalid)
        self.assertFalse(_eligible_processing_work(self.config))
        with self.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM memory_raw_events').fetchone()[0],0)
        first=self.capture()
        replay=self.capture()
        self.assertEqual([r['event']['id'] for r in first['receipts']],
                         [r['event']['id'] for r in replay['receipts']])
        self.assertEqual(first['receipts'][-1]['delivery']['acked_through'],2)
        self.assertEqual(len(set(r['event']['id'] for r in first['receipts'])),2)
        self.assertTrue(_eligible_processing_work(self.config))
        with self.assertRaisesRegex(ValueError,'immutable'):
            self.capture(self.messages[:1])
        with authorized_machine_batch(),self.assertRaisesRegex(ValueError,'rebundle'):
            capture(self.service,'a'*64,self.messages)

    def test_registered_stream_epoch_session_and_existing_individual_receipts(self):
        other=self.service.ingest_register('another-api-producer','another-session')
        for messages,reason in (
            ([row|{'delivery': row['delivery']|{'epoch':other['epoch']}} for row in self.messages],'stale'),
            ([row|{'delivery': row['delivery']|{'stream_id':other['stream_id'],'epoch':other['epoch']}}
              for row in self.messages],'registered session'),
        ):
            with self.assertRaisesRegex(ValueError,reason):
                self.capture(messages)
        with self.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM memory_raw_events').fetchone()[0],0)
        self.service.capture_message(position=1,**self.messages[0])
        with self.assertRaisesRegex(ValueError,'rebundle'):
            self.capture()
        with self.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM memory_raw_events').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM memory_ingest_receipts').fetchone()[0],1)


    def test_pending_batch_rejects_member_delete_at_storage_invariant(self):
        from sqlite3 import IntegrityError
        events=[r['event']['id'] for r in self.capture()['receipts']]
        with self.assertRaisesRegex(IntegrityError,'cancelled atomically'):
            with self.store.transaction(write=True) as db:
                db.execute('DELETE FROM memory_raw_events WHERE id=?',(events[0],))
        self.assertEqual(self.status()[0],'pending')
        self.assertTrue(all(self.service.queue.get(e).attempts==0 for e in events))

    def test_fresh_mode_owner_can_discover_neutral_batch_after_explicit_selection(self):
        from prototypes.assertion_memory.capture_batch import needs_wake
        from prototypes.assertion_memory.queue_session_control import annotate_source, status, update
        for stage in ('test','prod'):
            with self.subTest(stage=stage):
                with self.store.transaction(write=True) as db:
                    previous=status(db,stage=stage,fresh_only=True)
                    update(db, stage=stage, fresh_only=True,
                           selected_session_ids=[],expected_revision=previous['revision'])
                events=[r['event']['id'] for r in self.capture()['receipts']]
                with self.store.transaction(write=True) as db:
                    current=status(db,stage=stage,fresh_only=True)
                    self.assertEqual(current['selected_session_ids'],[])
                    self.assertEqual(current['sessions'],[{'id':self.session,'queued':2,'eligible':True}])
                    self.assertFalse(needs_wake(db))
                    items=[dict(id=event,status='pending') for event in events]
                    data=dict(queues=[dict(id='source',items=items)],processing_control={'paused':False})
                    annotate_source(db,data,[],fresh_only=True)
                    self.assertEqual([item['hold_reason'] for item in items],['session_excluded']*2)
                    update(db,stage=stage,fresh_only=True,
                           selected_session_ids=[self.session],expected_revision=current['revision'])
                    self.assertTrue(needs_wake(db))
                    annotate_source(db,data,[],fresh_only=True)
                    self.assertEqual([item['hold_reason'] for item in items],[None,None])

    def test_test_selection_and_owner_removal_cannot_claim_single_live_batch_member(self):
        from prototypes.assertion_memory.processing_control import Conflict
        from prototypes.assertion_memory.queue_item_removal import (
            _state, annotate, remove, revision, source_tombstoned)
        events=[r['event']['id'] for r in self.capture()['receipts']]
        ordinary=ServiceConfig(db=self.db,provider='subprocess',command=('unused',),
            processing_session_ids=[self.session],queue_sessions_revision='1'*32)
        self.assertTrue(_eligible_processing_work(ordinary))
        event=events[0]
        with self.store.transaction() as db:
            item={'id':event}
            annotate(db,{'queues':[{'id':'source','items':[item]}]})
            self.assertNotIn('remove_revision',item)
            self.assertIn('preview_revision',item)
            expected=revision(_state(db,'source',event),'source',event)
            self.assertIsNotNone(expected)
        with self.assertRaisesRegex(Conflict,'cannot be removed one item'):
            with self.store.transaction(write=True) as db:
                remove(db,stage='test',queue_id='source',item_id=event,expected_revision=expected,now='now')
        from contextlib import nullcontext
        import asyncio
        from httpx import ASGITransport, AsyncClient
        from prototypes.assertion_memory.native_pause import PATH, make_native_pause
        from prototypes.assertion_memory.queue_owner_domain import owner_operations
        perform=owner_operations(database=Path(self.db),release_lease=nullcontext,identity=lambda:('r','g'))
        actor,token='a'*64,'b'*64
        app=make_native_pause(actor=actor,token=token,prepare=lambda:None,change=lambda:None,
                             queue_operations=perform,queue_sessions=True)
        async def call():
            async with AsyncClient(transport=ASGITransport(app=app),base_url='https://base.example') as client:
                return await client.post(PATH,json={'stage':'test','actor':actor,'action':'item_remove',
                    'arguments':{'queue_id':'source','item_id':event,'expected_revision':expected}},
                    headers={'Authorization':'Bearer '+token})
        response=asyncio.run(call())
        self.assertEqual(response.status_code,409)
        self.assertEqual(response.json(),{'error':'queue_control_changed'})
        with self.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM memory_ingest_receipts').fetchone()[0],2)
            self.assertFalse(source_tombstoned(db,event))
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
        self.assertEqual(self.status()[0],'pending')
        self.assertTrue(all(self.service.queue.get(e).attempts==0 for e in events))
        self.assertTrue(all(self.service.queue.get_event(e) is not None for e in events))
        self.assertTrue(_eligible_processing_work(self.config))

    def test_worker_uses_same_frozen_cycle_and_publishes_original_receipts(self):
        from contextlib import contextmanager
        from prototypes.assertion_memory.capture_batch import run_next
        from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
        from .test_source_window import Cycle, body, draft

        rows=[row | {'position':i} for i,row in enumerate(self.messages)]
        ids=[r['event']['id'] for r in self.capture(rows)['receipts']]
        cycle=Cycle(body(draft('Fictional user: the kettle boils water.',0)),
                    missing={'option':1,'hint':'Include the second observed fact.'},
                    addition=body(draft('The assistant says the oven cooks bread.',1)))

        @contextmanager
        def runner(event_id):
            self.assertEqual(event_id,ids[0])
            yield cycle

        # Publication and queue receipts are real; the role responses are
        # scripted so omitted coverage can be guaranteed in a unit test.
        with patch.object(TracedThoughtWorker,'_prepare_source_assertions',return_value=None):
            self.assertTrue(run_next(self.config,self.store,lambda:False,capture_cycle=runner))
        self.assertEqual(cycle.calls.count('construct'),1)
        self.assertEqual([self.service.queue.get(e).status for e in ids],['completed','completed'])
        saved=list(self.service.thoughts.list_thoughts())
        self.assertEqual({t.origin['event_id'] for t in saved},set(ids))
        self.assertEqual({tuple(b['event_id'] for b in t.bases) for t in saved},{(eid,) for eid in ids})

    def test_live_registry_authorizes_any_machine_key_in_its_own_lane(self):
        import asyncio,sys
        from hashlib import sha256
        from uuid import uuid4
        from httpx import ASGITransport,AsyncClient
        from prototypes.assertion_memory.operation_registry import create_operations
        from prototypes.assertion_memory.release_catalog import export

        async def exercise():
            tool_dir=Path(__file__).resolve().parents[3]/'tools/assertion-memory-hosted-mcp'
            with patch.object(sys,'path',[str(tool_dir),*sys.path]):
                from compile_functional_release import compile_release
                from vm_relay import make_app
            release='assertion-memory-v9.9.9'
            canonical=await export('a'*40)
            pins={k:canonical[k] for k in ('revision','module_sha256','schema_sha256')}
            pins['registry']='base-typed-operations-v1'
            catalog=compile_release(canonical,pins,effects=False)
            keys=('c'*64,'d'*64)
            for lane,lane_key,foreign in (('test',keys[0],keys[1]),('prod',keys[1],keys[0])):
                extra='e'*64
                profile={'lane':lane,'base_release':release,'enabled_capabilities':['baseline_read'],
                         'catalog_sha256':catalog['catalog_sha256'],'require_catalog_identity':True}
                ops=create_operations(self.config,self.store,background=False)
                app=make_app(profile,catalog,'b'*64,lambda:(release,'f'*64),operations=ops,
                             machine_digests=tuple(sha256(k.encode()).hexdigest() for k in (lane_key,extra)))
                async with AsyncClient(transport=ASGITransport(app=app),base_url='https://memory.example') as client:
                    async def send(token,op,args,expected=None,path=None):
                        body={'request_id':str(uuid4()),'operation':op,'arguments':args}
                        if expected is not None:body['expected']=expected
                        return await client.post(path or '/memory-api-'+lane,json=body,
                                                 headers={'Authorization':'Bearer '+token})
                    for key in (lane_key,extra):
                        descriptor=(await send(key,'catalog',{})).json()
                        self.assertEqual(descriptor['environment'],lane)
                        self.assertEqual(descriptor['capability'],'machine')
                        self.assertIn('memory_capture_batch',{d['name'] for d in descriptor['tools']})
                        identity={k:descriptor[k] for k in ('release','generation','catalog_sha256')}
                        body={'batch_id':self.batch_id,'messages':self.messages}
                        response=await send(key,'memory_capture_batch',body,identity)
                        self.assertEqual(response.status_code,200,response.text)
                        self.assertEqual(response.json()['result']['receipts'][-1]['delivery']['acked_through'],2)
                    self.assertEqual((await send(foreign,'memory_capture_batch',body,identity)).status_code,401)
                    self.assertEqual((await send('b'*64,'memory_capture_batch',body,identity,
                                                 '/memory-mcp-'+lane+'-tools')).status_code,400)

        asyncio.run(exercise())

    def _early_failure(self, phase):
        from contextlib import contextmanager
        from prototypes.assertion_memory.capture_batch import run_next
        from prototypes.assertion_memory.model import ModelError

        class BrokenCycle:
            def construct(self, envelope):
                if phase == 'provider_construct':
                    raise ModelError('untrusted exception details never persist in failure code')
                return {'thoughts': [], 'needs_detail': None}

            def source_coverage(self, *_args):
                raise ModelError('untrusted coverage details never persist in failure code')

        @contextmanager
        def cycle(_event):
            yield BrokenCycle()

        received = self.capture()
        self.assertTrue(run_next(self.config,self.store,lambda:False,capture_cycle=cycle))
        self.assertEqual(tuple(self.status()),('blocked','batch_source_'+phase))
        replay = self.capture()
        self.assertEqual([r['event']['id'] for r in replay['receipts']],
                         [r['event']['id'] for r in received['receipts']])
        self.assertEqual(tuple(self.status()),('blocked','batch_source_'+phase))
        self.assertFalse(run_next(self.config,self.store,lambda:False,capture_cycle=cycle))
        with self.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM memory_raw_events').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM memory_ingest_receipts').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM memory_assertions').fetchone()[0],0)
            self.assertEqual(db.execute("SELECT DISTINCT error FROM memory_capture_jobs").fetchall()[0][0],
                             'Atomic source batch requires manual review')

    def test_transport_modelerror_keeps_safe_source_phase_without_replay(self):
        self._early_failure('provider_construct')

    def test_empty_extraction_coverage_modelerror_preserves_safe_phase(self):
        self._early_failure('coverage_review')
