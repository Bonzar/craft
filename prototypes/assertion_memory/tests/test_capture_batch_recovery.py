from contextlib import nullcontext
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prototypes.assertion_memory import capture_batch, processing_control
from prototypes.assertion_memory.mcp_server import ServiceConfig
from prototypes.assertion_memory.model import ModelError
from prototypes.assertion_memory.queue_owner_domain import owner_operations
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.tests.test_capture_batch import CaptureBatchTest as Seed


class OwnerBatchRetryTest(unittest.TestCase):
    def setUp(self):
        self.f=Seed(); self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.f.capture()
        self.db=self.f.store
        self.id=self.f.batch_id
        self.path=Path(self.f.db).resolve()
        self.identity=lambda:('release','generation')
        self.owner=self.operations()
        self.auth=lambda _db: None
        with patch('prototypes.assertion_memory.thought_processing.TracedThoughtWorker._publish_source_window',
                   side_effect=ModelError('synthetic legacy no-publication case')):
            self.assertTrue(capture_batch.run_next(self.f.config,self.db,lambda:False))
        self.assertEqual(tuple(self.f.status()),('blocked','batch_source_group_dispatch'))
        # The old release wrote a different code before phase tagging existed.
        with self.db.transaction(write=True) as d:
            d.execute("UPDATE memory_capture_batches SET error_code='batch_ModelError' WHERE batch_id=?",(self.id,))
        self.pause()

    def operations(self,stage='test'):
        return owner_operations(database=self.path,release_lease=nullcontext,identity=lambda:self.identity(),stage=stage)

    def pause(self, paused=True):
        with self.db.transaction(write=True) as d:
            _,r=processing_control.read_control(d)
            processing_control.set_control(d,paused=paused,expected_revision=r)

    def prepare(self):
        return self.owner('batch_retry_prepare',{'batch_id':self.id},self.auth)

    def confirm(self, revision, acknowledge=True):
        return self.owner('batch_retry_commit',{'batch_id':self.id,'expected_revision':revision,'acknowledge_legacy_unknown':acknowledge},self.auth)

    def test_exact_batch_retry_is_authorized_idempotent_and_no_new_raw(self):
        before=self.f.capture()
        with self.db.transaction() as d:
            attempts=[r[0] for r in d.execute('select attempts from memory_capture_jobs')]
        info=self.prepare()
        self.assertEqual((info['reason'],info['expected_members']),('batch_ModelError',2))
        self.assertTrue(info['legacy_ack_required'])
        with self.assertRaises(processing_control.Conflict):self.confirm(info['revision'],False)
        self.assertTrue(self.confirm(info['revision'])['paused'])
        with self.assertRaises(processing_control.Conflict):self.confirm(info['revision'])
        self.assertEqual(tuple(self.f.status()),('pending',None))
        self.assertEqual(before,self.f.capture())
        with self.db.transaction() as d:
            self.assertEqual(tuple(d.execute('select count(*) from memory_ingest_receipts').fetchone()),(2,))
            self.assertEqual(tuple(d.execute('select count(*) from memory_raw_events').fetchone()),(2,))
            self.assertEqual([tuple(r) for r in d.execute('select status,attempts from memory_capture_jobs')],
                             [('waiting_model',a) for a in attempts])
            self.assertEqual(tuple(d.execute('select batch_id,reason,members from memory_capture_batch_recovery_audit').fetchone()),
                             (self.id,info['reason'],2))
        self.assertFalse(capture_batch.run_next(self.f.config,self.db,lambda:False))

    def test_recovery_never_repeats_unknown_batch_in_same_generation(self):
        info=self.prepare()
        self.assertTrue(self.confirm(info['revision'])['requeued'])
        # Fixture emulates an old worker reporting another unknown outcome.
        with self.db.transaction(write=True) as d:
            d.execute("UPDATE memory_capture_batches SET state='blocked',error_code='batch_ModelError'")
            d.execute("UPDATE memory_capture_jobs SET status='failed',updated_at='changed',waiting_model=0")
        with self.assertRaisesRegex(processing_control.Conflict,'already attempted'):
            self.prepare()
        self.assertEqual(tuple(self.f.status()),('blocked','batch_ModelError'))
        with self.db.transaction() as d:
            self.assertEqual(d.execute('select count(*) from memory_capture_batch_recovery_audit').fetchone()[0],1)

    def test_must_pause_have_correct_stage_and_use_owner_boundary(self):
        self.pause(False)
        with self.assertRaises(processing_control.Conflict):self.prepare()
        self.pause()
        with self.assertRaises(processing_control.Conflict):
            self.owner('batch_retry_prepare',{'batch_id':self.id})
        with self.assertRaises(processing_control.Conflict):
            self.operations('prod')('batch_retry_prepare',{'batch_id':self.id},self.auth)
        self.assertEqual(tuple(self.f.status()),('blocked','batch_ModelError'))

    def test_stale_revision_and_active_lease_fail_closed(self):
        from prototypes.assertion_memory.database_clear import database_lease
        first=self.prepare()
        with self.db.transaction(write=True) as d:
            d.execute("UPDATE memory_capture_jobs SET updated_at='changed' WHERE id=(SELECT min(id) FROM memory_capture_jobs)")
        with self.assertRaises(processing_control.Conflict):self.confirm(first['revision'])
        current=self.prepare()
        with database_lease(self.path,exclusive=True,worker=True),self.assertRaises(processing_control.Conflict):
            self.confirm(current['revision'])
        self.assertEqual(self.f.status()[0],'blocked')

    def test_unknown_provider_outcome_and_publication_provenance_deny(self):
        raw=self.f.capture()['receipts'][0]['event']['id']
        with self.db.transaction(write=True) as d:
            d.execute("UPDATE memory_capture_batches SET error_code='provider_outcome_unknown'")
        with self.assertRaises(processing_control.Conflict):self.prepare()
        with self.db.transaction(write=True) as d:
            d.execute("UPDATE memory_capture_batches SET error_code='batch_ModelError'")
        self.assertEqual(self.prepare()['reason'],'batch_ModelError')
        self.f.service.thoughts.publish('A recovered graph record already exists.',
            origin={'kind':'source_interpretation','event_id':raw,'scope':'own','session_id':self.f.session})
        with self.assertRaises(processing_control.Conflict):self.prepare()

    def test_different_batch_unchanged_and_reset_or_epoch_conflicts(self):
        different='e'*64
        separate=[
            row|{'message_id':'independent-'+str(i),'delivery':row['delivery']|{'seq':i+3}}
            for i,row in enumerate(self.f.messages)]
        with capture_batch.authorized_machine_batch():
            capture_batch.capture(self.f.service,different,separate)
        info=self.prepare()
        with self.db.transaction(write=True) as d:
            d.execute("UPDATE memory_ingest_streams SET epoch='different'")
        with self.assertRaises(processing_control.Conflict):self.confirm(info['revision'])
        first=self.prepare()
        with self.db.transaction(write=True) as d:
            d.execute("CREATE TABLE memory_database_clear_state(singleton integer, revision text)")
            d.execute("INSERT INTO memory_database_clear_state VALUES(1,'test-updated-generation')")
        with self.assertRaises(processing_control.Conflict):self.confirm(first['revision'])
        self.assertTrue(self.confirm(self.prepare()['revision'])['requeued'])
        with self.db.transaction() as d:
            self.assertEqual(tuple(d.execute('SELECT state,error_code FROM memory_capture_batches WHERE batch_id=?',
                                             (different,)).fetchone()),('pending',None))
            self.assertEqual(d.execute('SELECT count(*) FROM memory_capture_batch_recovery_audit').fetchone()[0],1)
            self.assertEqual(d.execute('SELECT count(*) FROM memory_ingest_receipts').fetchone()[0],4)

    def test_native_browser_same_origin_one_shot_and_wrong_batch(self):
        from starlette.testclient import TestClient
        from prototypes.assertion_memory.browser_api.app import create_app
        from prototypes.assertion_memory.browser_owner_binding import (
            base_owner_browser, NativeOwnerAuthority)
        from dataclasses import replace
        origin='https://fixture-recovery.example'
        regular=replace(self.f.config,db=str(self.path))
        api=base_owner_browser(stage='test',config=regular,verified_identity=self.identity,
            release_lease=nullcontext,interactive_enabled=False,
            authority=NativeOwnerAuthority(self.path,lambda:True,True,True,True))
        app=create_app(self.path,self.path.parent/'viewer',password='fictional-owner-pass',
                       public_origin=origin,browser_owner_api=api)
        route='/api/v1/processing/items/retry-batch'
        with TestClient(app,base_url=origin) as c:
            body={'stage':'test','batch_id':self.id}
            headers={'origin':origin}
            self.assertEqual(c.post(route+'/prepare',headers=headers,json=body).status_code,401)
            self.assertEqual(c.post('/api/v1/session',headers=headers,json={'password':'fictional-owner-pass'}).status_code,200)
            self.assertEqual(c.post(route+'/prepare',headers={'origin':'https://other.example'},json=body).status_code,403)
            res=c.post(route+'/prepare',headers=headers,json=body)
            self.assertEqual(res.status_code,200,res.text)
            draft=res.json()
            command=body|{'confirmation':'ПОВТОРИТЬ TEST С НЕИЗВЕСТНОЙ ФАЗОЙ','expected_revision':draft['revision']}
            self.assertEqual(c.put(route,headers=headers,json=command).status_code,403)
            signed=headers|{'x-csrf-token':draft['csrf_token']}
            self.assertEqual(c.put(route,headers=signed,json=command|{'batch_id':'d'*64}).status_code,403)
            ready=c.put(route,headers=signed,json=command)
            self.assertEqual(ready.status_code,200,ready.text)
            self.assertTrue(ready.json()['paused'])
            self.assertEqual(c.put(route,headers=signed,json=command).status_code,403)

    def test_release_change_conflict_preserves_batch(self):
        baseline=self.identity
        info=self.prepare()
        self.identity=lambda:('replacement-release','generation')
        with self.assertRaises(processing_control.Conflict):self.confirm(info['revision'])
        self.identity=baseline
        self.assertEqual(self.f.status()[0],'blocked')

class UnsettledProviderRecoveryTest(unittest.TestCase):
    def test_acked_no_terminal_is_not_recoverable_in_review_or_coverage(self):
        from contextlib import contextmanager
        from prototypes.assertion_memory.frozen_single_source import FrozenSingleSource
        from prototypes.assertion_memory.turn_source.capture_repair import RepairDenied, Session

        for phase in ('source_review','coverage_review'):
            with self.subTest(phase=phase):
                fixture=Seed();fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                fixture.capture()
                ack=[]
                class Wire:
                    process=None
                    def is_open(self):return True
                    def call(self,*_):return {'turn':{'id':'fixture-turn'}}
                    def events(self):return iter(())
                def no_terminal(*_, **__):
                    session=Session(Wire(),None,())
                    session.thread_id='fixture-thread'
                    session.process=None
                    try:
                        return session.turn({'operation':phase},{},on_turn_started=ack.append)
                    except RepairDenied as error:
                        # Exactly the risk: an upper-layer ModelError must not
                        # make an acknowledged, unsettled turn safe to repeat.
                        raise ModelError('unsafe transport wrapper fixture') from error
                class Cycle:
                    def construct(self,_):return {'thoughts':[],'needs_detail':None}
                    source_coverage=staticmethod(no_terminal)
                @contextmanager
                def opened(_):yield Cycle()
                patcher=patch.object(FrozenSingleSource,'review',no_terminal) if phase=='source_review' else nullcontext()
                with patcher:
                    self.assertTrue(capture_batch.run_next(fixture.config,fixture.store,lambda:False,capture_cycle=opened))
                self.assertEqual(ack,['fixture-turn'])
                self.assertEqual(tuple(fixture.status()),('blocked','batch_source_'+phase))
                with fixture.store.transaction(write=True) as db:
                    _,r=processing_control.read_control(db)
                    processing_control.set_control(db,paused=True,expected_revision=r)
                owner=owner_operations(database=Path(fixture.db).resolve(),release_lease=nullcontext,
                    identity=lambda:('fixture-release','fixture-generation'),stage='test')
                with self.assertRaises(processing_control.Conflict):
                    owner('batch_retry_prepare',{'batch_id':fixture.batch_id},lambda _:None)
                self.assertEqual(tuple(fixture.status()),('blocked','batch_source_'+phase))

class NativeBatchPhaseBoundaryTest(unittest.TestCase):
    def test_assertion_plan_and_atomic_publish_fail_closed_and_preserve_originals(self):
        from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
        from prototypes.assertion_memory.frozen_single_source import FrozenSingleSource
        for stage, method in (('assertion_plan','_prepare_source_assertions'),('atomic_publish','_source')):
            with self.subTest(stage=stage):
                fixture=Seed();fixture.setUp()
                try:
                    original=fixture.capture()
                    args={'capture_cycle':lambda _id:object()}
                    with patch.object(FrozenSingleSource,'extract_sources',
                                      side_effect=lambda events,*a,**k:{e.id:[] for e in events}),patch.object(
                            TracedThoughtWorker,method,side_effect=ModelError('synthetic private detail')):
                        self.assertTrue(capture_batch.run_next(fixture.config,fixture.store,lambda:False,**args))
                    self.assertEqual(tuple(fixture.status()),('blocked','batch_source_'+stage))
                    with fixture.store.transaction() as raw:
                        self.assertEqual(raw.execute('select count(*) from memory_ingest_receipts').fetchone()[0],2)
                        self.assertEqual(raw.execute("select count(*) from memory_capture_jobs where status='failed'").fetchone()[0],2)
                        self.assertEqual(raw.execute('select count(*) from memory_thought_versions').fetchone()[0],0)
                    self.assertEqual([x['event']['id'] for x in original['receipts']],
                                     [x['event']['id'] for x in fixture.capture()['receipts']])
                finally:
                    fixture.doCleanups()

    def test_attempt_distinguishes_ordinary_preparation_and_atomic_current_slot(self):
        import json
        from dataclasses import replace
        from types import SimpleNamespace
        from prototypes.assertion_memory.frozen_single_source import FrozenSingleSource
        from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
        for stage,expected in (
            ('assertion_plan',(0,'ordinary','not_single','ordinary_research')),
            ('atomic_publish',(1,'empty','no_drafts','atomic_publish')),
        ):
            with self.subTest(stage=stage):
                fixture=Seed();fixture.setUp()
                try:
                    original=fixture.capture()
                    ids=[r['event']['id'] for r in original['receipts']]
                    def fail(*_,**__):raise ModelError('SENSITIVE source body')
                    def extract(events,*_,**__):
                        if stage=='atomic_publish':return {e.id:[] for e in events}
                        return {e.id:[({'text':e.prompt}, [
                            {'event_id':e.id,'span':{'start':0,'end':len(e.prompt)},'meaning':e.prompt}
                        ])]*2 for e in events}
                    source=TracedThoughtWorker._source
                    def publish(worker,claim):
                        if claim.job.event_id==ids[1]:fail()
                        return source(worker,claim)
                    with (patch.object(FrozenSingleSource,'extract_sources',side_effect=extract),
                          patch.object(TracedThoughtWorker,'_source',publish),
                          self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',
                                          level='WARNING') as log):
                        config=replace(fixture.config,_deployment_stage='test',provider='codex',
                                       model='gpt-6.2-sol',command=(),capture_app_server_workdir='/tmp',
                                       capture_app_server_roles=True,capture_app_server_socket='/fixture.sock')
                        self.assertTrue(capture_batch.run_next(config,fixture.store,lambda:False,
                            capture_cycle=lambda _id:nullcontext(SimpleNamespace(research=fail))))
                    self.assertEqual(len(log.records),1)
                    body=json.loads(log.records[0].getMessage().split(': ',1)[1])
                    self.assertEqual(tuple(body[k] for k in ('slot','route','admission','step')),expected)
                    self.assertEqual((body['terminal'],body['code']),('blocked','batch_source_'+stage))
                    self.assertNotIn('SENSITIVE',log.records[0].getMessage())
                    with MemoryStore(fixture.db) as reopen,reopen.transaction() as db:
                        self.assertEqual(tuple(db.execute('select state,error_code from memory_capture_batches').fetchone()),
                                         ('blocked','batch_source_'+stage))
                        self.assertEqual(db.execute('select count(*) from memory_thought_versions').fetchone()[0],0)
                        self.assertEqual(db.execute('select count(*) from memory_ingest_receipts').fetchone()[0],2)
                finally:
                    fixture.doCleanups()

    def test_worker_setup_and_group_claim_model_errors_are_boundary_classified(self):
        from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
        for stage, target, name in (('worker_setup',ServiceConfig,'service'),
                                    ('group_claim',TracedThoughtWorker,'_claim_source_group')):
            with self.subTest(stage=stage):
                fixture=Seed();fixture.setUp()
                try:
                    fixture.capture()
                    with patch.object(target,name,side_effect=ModelError('not included in code')):
                        self.assertTrue(capture_batch.run_next(fixture.config,fixture.store,lambda:False))
                    self.assertEqual(tuple(fixture.status()),('blocked','batch_source_'+stage))
                finally:
                    fixture.doCleanups()

    def test_terminal_storage_error_logs_safe_boundary_and_does_not_replay(self):
        from sqlite3 import IntegrityError
        fixture=Seed();fixture.setUp()
        try:
            fixture.capture()
            with fixture.store.transaction(write=True) as raw:
                raw.execute("""CREATE TRIGGER terminal_failure BEFORE UPDATE OF state ON memory_capture_batches
                    WHEN old.state='dispatching' AND new.state='blocked'
                    BEGIN SELECT raise(ABORT,'synthetic private SQL text'); END""")
            with patch('prototypes.assertion_memory.thought_processing.TracedThoughtWorker._publish_source_window',
                       side_effect=ModelError('synthetic private model text')), self.assertLogs(
                       'prototypes.assertion_memory.capture_batch',level='WARNING') as captured:
                with self.assertRaises(IntegrityError):
                    capture_batch.run_next(fixture.config,fixture.store,lambda:False)
            self.assertEqual(captured.output,[
                'WARNING:prototypes.assertion_memory.capture_batch:source batch boundary=terminal_transaction kind=storage_error'])
            self.assertEqual(tuple(fixture.status()),('dispatching',None))
            with fixture.store.transaction(write=True) as raw:
                raw.execute('DROP TRIGGER terminal_failure')
                capture_batch.fence_interrupted(raw)
            self.assertEqual(tuple(fixture.status()),('blocked','provider_outcome_unknown'))
        finally:
            fixture.doCleanups()

    def test_claim_transaction_storage_error_has_no_dispatch_or_provider_call(self):
        from sqlite3 import IntegrityError
        fixture=Seed();fixture.setUp()
        try:
            fixture.capture()
            with fixture.store.transaction(write=True) as raw:
                raw.execute("""CREATE TRIGGER claim_failure BEFORE UPDATE OF state ON memory_capture_batches
                    WHEN old.state='pending' AND new.state='dispatching'
                    BEGIN SELECT raise(ABORT,'private SQL sentinel'); END""")
            with patch('prototypes.assertion_memory.thought_processing.TracedThoughtWorker.process_source_group') as worker, self.assertLogs(
                       'prototypes.assertion_memory.capture_batch',level='WARNING') as log:
                with self.assertRaises(IntegrityError):
                    capture_batch.run_next(fixture.config,fixture.store,lambda:False)
                worker.assert_not_called()
            self.assertEqual(log.output,[
                'WARNING:prototypes.assertion_memory.capture_batch:source batch boundary=claim_transaction kind=storage_error'])
            self.assertEqual(tuple(fixture.status()),('pending',None))
        finally:
            fixture.doCleanups()

    def test_terminal_read_error_and_noncompletion_are_not_legacy_or_semantic_no(self):
        from prototypes.assertion_memory.queue import CaptureQueue
        for failure,code in ((False,'batch_source_terminal_unconfirmed'),(True,'batch_source_terminal_read')):
            with self.subTest(failure=failure):
                fixture=Seed();fixture.setUp()
                try:
                    fixture.capture()
                    read=patch.object(CaptureQueue,'get',side_effect=ModelError('private result sentinel')) if failure else nullcontext()
                    with read,patch('prototypes.assertion_memory.thought_processing.TracedThoughtWorker.process_source_group'):
                        self.assertTrue(capture_batch.run_next(fixture.config,fixture.store,lambda:False))
                    self.assertEqual(tuple(fixture.status()),('blocked',code))
                    with fixture.store.transaction() as db:
                        self.assertEqual(db.execute("select count(*) from memory_capture_jobs where status='failed'").fetchone()[0],2)
                finally:
                    fixture.doCleanups()
