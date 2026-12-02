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











    def test_batch_and_single_share_worker_and_producer_context(self):
        from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
        from prototypes.assertion_memory.thought_processing_selection import MACHINE_DELIVERY_ONLY

        rows = [row | {'position': i} for i, row in enumerate(self.messages)]
        ids = [r['event']['id'] for r in self.capture(rows)['receipts']]
        single = self.service.capture_message(**(rows[1] | {
            'session_id': 'standalone-session', 'message_id': 'standalone-message',
            'delivery':None, 'position':0,
        }))['event']['id']
        worker = TracedThoughtWorker(self.service.queue, self.service.engine,
            lock_owned=True, processing_session_ids=MACHINE_DELIVERY_ONLY)
        claims = [worker._claim_source() for _ in ids]
        self.assertEqual([claim.job.event_id for claim in claims], ids)
        self.assertIsNone(worker._claim_source())
        later = self.service.queue.get_event(ids[1])
        self.assertEqual(later.metadata['role'], 'assistant')
        self.assertEqual([event.id for event in worker._context(later)], ids[:1])
        ordinary = TracedThoughtWorker(self.service.queue, self.service.engine,
            lock_owned=True, processing_session_ids=('standalone-session',))
        self.assertEqual(ordinary._claim_source().job.event_id, single)

    def test_existing_pending_envelope_leaves_each_ordinary_job_intact(self):
        from prototypes.assertion_memory.capture_batch import retire_processing_state

        ids = [r['event']['id'] for r in self.capture()['receipts']]
        with self.store.transaction(write=True) as db:
            db.execute("UPDATE memory_capture_batches SET state='pending'")
            retire_processing_state(db)
            retire_processing_state(db)
            self.assertEqual(db.execute("SELECT state FROM memory_capture_batches").fetchone()[0],'accepted')
        self.assertEqual([self.service.queue.get(e).event_id for e in ids], ids)
        self.assertTrue(_eligible_processing_work(self.config))
        self.assertEqual([r['event']['id'] for r in self.capture()['receipts']], ids)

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


