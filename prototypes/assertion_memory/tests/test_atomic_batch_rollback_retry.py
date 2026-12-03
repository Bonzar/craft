"""SQLite integration: replay only a proved rollback of native batch publication."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from prototypes.assertion_memory.capture_batch import (
    authorized_machine_batch, capture, fence_interrupted, run_next,
)
from prototypes.assertion_memory.capture_question_research import PreparedProcessing
from prototypes.assertion_memory.mcp_server import ServiceConfig
from prototypes.assertion_memory.model import ModelError
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
from prototypes.assertion_memory.thought_store import ThoughtConflict
from .test_source_window import Cycle, body, draft


_WRITE_CONFLICT_CODE = 'atomic_rollback_write_version_conflict'


class Interrupted(BaseException):
    """A worker process dies without handing the scheduler a known outcome."""


class BatchRollbackRetryTest(TestCase):
    def setUp(self):
        directory=self.enterContext(TemporaryDirectory())
        self.db=str(Path(directory)/'retry.sqlite3')
        self.store=self.enterContext(MemoryStore(self.db))
        self.config=ServiceConfig(db=self.db,provider='subprocess',command=('unused',),
                                  processing_session_ids=[])
        self.service=self.config.service(self.store)
        self.session='00000000-0000-0000-0000-000000000111'
        stream=self.service.ingest_register('fixture-retry-supplier', self.session)
        self.batch_id='c'*64
        self.messages=[
            dict(session_id=self.session,message_id=str(i),actor_id='fiction-user',
                 role='user',text=text,source='fixture://conflict/'+str(i),position=i,
                 delivery={k:stream[k] for k in ('stream_id','epoch')} | {'seq':i})
            for i,text in enumerate(('The kettle boils water.', 'The oven cooks bread.'),1)
        ]
        self.ids=self.capture()
        self.constructs=[]
        self.preparations=[]
        self.commit_observations=[]

    def capture(self):
        with authorized_machine_batch():
            receipt=capture(self.service,self.batch_id,self.messages)
        return [row['event']['id'] for row in receipt['receipts']]

    @contextmanager
    def runner(self,event_id):
        self.assertEqual(event_id,self.ids[0])
        cycle=Cycle(body(draft('The kettle boils water.',0),draft('The oven cooks bread.',1)))
        self.constructs.append(cycle)
        yield cycle

    def status(self):
        with self.store.transaction() as db:
            state,code=db.execute("SELECT state,error_code FROM memory_capture_batches WHERE batch_id=?",
                                  (self.batch_id,)).fetchone()
            exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='memory_capture_batch_retry'").fetchone()
            note=(db.execute("SELECT first_error_code FROM memory_capture_batch_retry WHERE batch_id=?",
                             (self.batch_id,)).fetchone() if exists else None)
            return state,code,int(note is not None),note[0] if note else None


    def saved(self):
        return list(self.service.thoughts.list_thoughts())

    @staticmethod
    def stale_commit(worker):
        research=SimpleNamespace(engine=worker.engine,
                                 selection=SimpleNamespace(thoughts=worker.engine.thoughts))
        # The real commit's own version-fence raises the typed signal.
        target=SimpleNamespace(id='no-longer-current-sensitive-marker',version=1)
        return PreparedProcessing(research,{},target=target).commit()

    def dispatch(self,failure=None,*,fresh_connection=False,capture_cycle=None):
        test=self

        class Commit:
            def __init__(self,worker):
                self.worker=worker

            def commit(self):
                test.commit_observations.append(
                    (tuple(t.origin['event_id'] for t in self.worker.engine.thoughts.list_thoughts()),
                     tuple(self.worker.queue.get(e).status for e in test.ids)))
                if failure=='version':
                    return test.stale_commit(self.worker)
                if failure=='permanent':
                    raise ThoughtConflict('invalid input with sensitive-marker')
                raise ModelError('provider uncertain with sensitive-marker')

        def prepare(worker,event,_):
            if worker._capture_assertion_plans is not None:
                return worker._capture_assertion_plans[event.id]
            self.preparations.append(event.id)
            return [Commit(worker)] if failure and event.id==self.ids[1] else None

        with patch.object(TracedThoughtWorker,'_prepare_source_assertions',prepare):
            if fresh_connection:
                with MemoryStore(self.db) as reopened:
                    return run_next(self.config,reopened,lambda:False,capture_cycle=capture_cycle or self.runner)
            return run_next(self.config,self.store,lambda:False,capture_cycle=capture_cycle or self.runner)

    def assert_native_receipts(self):
        self.assertEqual(self.capture(),self.ids)
        with self.store.transaction() as db:
            for table in ('memory_raw_events','memory_message_receipts','memory_ingest_receipts',
                          'memory_capture_batch_members'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],2,table)

    def test_real_rolled_back_batch_researches_once_and_startup_keeps_immutable_identity(self):
        self.assertTrue(self.dispatch('version'))
        self.assertEqual(self.commit_observations,[((self.ids[0],),('completed','running'))])
        self.assertEqual(self.saved(),[])
        self.assertEqual(self.status(),('pending',_WRITE_CONFLICT_CODE,1,_WRITE_CONFLICT_CODE))
        self.assertEqual([self.service.queue.get(e).status for e in self.ids],['pending']*2)
        self.assert_native_receipts()

        with MemoryStore(self.db) as reopened, reopened.transaction(write=True) as db:
            fence_interrupted(db)
        self.assertTrue(self.dispatch(fresh_connection=True))
        self.assertEqual([c.calls.count('construct') for c in self.constructs],[1,1])
        self.assertEqual(self.preparations,self.ids*2)
        self.assertEqual(self.status(),('completed',None,1,_WRITE_CONFLICT_CODE))
        self.assertEqual({t.origin['event_id'] for t in self.saved()},set(self.ids))
        self.assertEqual(len(self.saved()),2)
        self.assert_native_receipts()
        self.assertFalse(self.dispatch())

    def test_second_rollback_is_terminal_across_restarts_and_api_dedup(self):
        self.assertTrue(self.dispatch('version'))
        self.assertTrue(self.dispatch('version',fresh_connection=True))
        self.assertEqual(self.saved(),[])
        self.assertEqual(self.status(),('blocked',_WRITE_CONFLICT_CODE,1,_WRITE_CONFLICT_CODE))
        self.assertEqual([self.service.queue.get(e).status for e in self.ids],['failed']*2)
        self.assert_native_receipts()
        self.assertFalse(self.dispatch(fresh_connection=True))
        self.assertEqual(len(self.constructs),2)

    def test_unclassified_permanent_failure_is_never_retried(self):
        self.assertTrue(self.dispatch('permanent'))
        self.assertEqual(self.status(),('blocked','batch_ModelError',0,None))
        self.assertEqual(self.saved(),[])
        self.assertFalse(self.dispatch(fresh_connection=True))
        self.assertNotIn('sensitive-marker',str(self.status()))

    def test_unknown_retry_provider_dispatch_is_fenced_and_never_armed_again(self):
        self.assertTrue(self.dispatch('version'))

        @contextmanager
        def killed(_):
            raise Interrupted()
            yield

        with self.assertRaises(Interrupted):
            self.dispatch(capture_cycle=killed,fresh_connection=True)
        self.assertEqual(self.status()[0],'dispatching')
        with MemoryStore(self.db) as reopened, reopened.transaction(write=True) as db:
            fence_interrupted(db)
        self.assertEqual(self.status(),('blocked','provider_outcome_unknown',1,_WRITE_CONFLICT_CODE))
        self.assertFalse(self.dispatch(fresh_connection=True))
        self.assert_native_receipts()

    def test_missing_receipt_fences_before_model_dispatch(self):
        with self.store.transaction(write=True) as db:
            db.execute('DELETE FROM memory_ingest_receipts WHERE event_id=?',(self.ids[1],))
        self.assertTrue(self.dispatch())
        self.assertEqual(self.status(),('blocked','batch_receipt_fence_invalid',0,None))
        self.assertEqual(self.constructs,[])
        self.assertEqual(self.saved(),[])

    def test_receipt_change_after_rollback_prevents_requeue(self):
        cancel=TracedThoughtWorker._cancel_source

        def corrupt_receipt(worker,db,claim,**kwargs):
            cancel(worker,db,claim,**kwargs)
            db.execute("UPDATE memory_message_receipts SET payload='changed' WHERE event_id=?",
                       (claim.job.event_id,))

        with patch.object(TracedThoughtWorker,'_cancel_source',corrupt_receipt):
            self.assertTrue(self.dispatch('version'))
        self.assertEqual(self.saved(),[])
        self.assertEqual(self.status(),('blocked','atomic_rollback_receipt_fence_invalid',0,None))
        self.assertFalse(self.dispatch())

    def test_pending_retry_requires_original_receipt_fingerprint_after_restart(self):
        self.assertTrue(self.dispatch('version'))
        with MemoryStore(self.db) as reopened, reopened.transaction(write=True) as db:
            db.execute("UPDATE memory_message_receipts SET payload='changed' WHERE event_id=?",
                       (self.ids[1],))
        self.assertTrue(self.dispatch(fresh_connection=True))
        self.assertEqual(self.status(),('blocked','batch_receipt_fence_invalid',1,_WRITE_CONFLICT_CODE))
        self.assertEqual(len(self.constructs),1)
        self.assertEqual(self.saved(),[])
