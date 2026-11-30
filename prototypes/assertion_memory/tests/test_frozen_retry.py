import json
from contextlib import contextmanager
from types import SimpleNamespace
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ..frozen_retry import (
    arm_frozen_dispatch, classify_frozen_failure, close_frozen_dispatch, frozen_checkpoint,
)
from ..model import ModelError
from ..frozen_single_source import FrozenSingleSource
from ..queue import CaptureQueue
from ..thought_worker import ThoughtWorker
from ..thought_engine import SourceDraftRepairPending
from ..turn_source.capture_repair import MatchedProviderTurnFailed, RepairProviderUncertain, Session


class FrozenRetryTest(unittest.TestCase):
    def setUp(self):
        self.file = Path(self.enterContext(tempfile.TemporaryDirectory()))/'test.sqlite3'
        self.db = self.connect()
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE memory_capture_jobs(id TEXT PRIMARY KEY, phase, status, extracted_ids,
              error, lease_token, lease_until, updated_at, available_at, attempts);
            INSERT INTO memory_capture_jobs(id,phase,status,extracted_ids,lease_token)
              VALUES ('job','extract','running','[]','claim');
            CREATE TABLE memory_source_audit_requests(event_id,status,evidence_json);
            CREATE TABLE memory_source_draft_checkpoints(job_id TEXT PRIMARY KEY, progress TEXT);
            CREATE TABLE example_published(job_id TEXT PRIMARY KEY);
        """)
        self.digest = 'a'*64

    def connect(self):
        return sqlite3.connect(self.file, isolation_level=None, timeout=.01)

    def arm(self, db=None, digest=None):
        return arm_frozen_dispatch(db or self.db, 'job', 'extract', digest or self.digest)

    def fail(self, error):
        return classify_frozen_failure(self.db, 'job', error)

    def history(self):
        return frozen_checkpoint(self.db, 'job')['dispatch_history']

    def test_matched_failed_then_success_without_duplicate_publication(self):
        self.arm()
        self.assertTrue(self.fail(MatchedProviderTurnFailed('provider turn failed'))[0])
        self.arm()
        with self.assertRaises(ModelError):
            self.arm()
        self.db.execute('BEGIN IMMEDIATE')
        self.db.execute("INSERT INTO example_published VALUES ('job')")
        close_frozen_dispatch(self.db, 'job')
        self.db.execute("UPDATE memory_capture_jobs SET phase='done',status='completed',extracted_ids='[1]'")
        self.db.commit()
        with self.assertRaises(ModelError):
            self.arm()
        self.assertEqual(self.db.execute('SELECT count(*) FROM example_published').fetchone()[0], 1)
        self.assertEqual([x['outcome'] for x in self.history()], ['matched_failed','completed'])

    def test_concurrent_writer_never_gets_second_arm(self):
        other = self.connect()
        self.addCleanup(other.close)
        self.db.execute('BEGIN IMMEDIATE')
        self.arm()
        with self.assertRaises(sqlite3.OperationalError):
            other.execute('BEGIN IMMEDIATE')
        self.db.commit()
        other.execute('BEGIN IMMEDIATE')
        with self.assertRaises(ModelError):
            self.arm(other)
        other.rollback()

    def test_unknown_error_and_crash_do_not_reopen(self):
        self.arm()
        with self.assertRaises(ModelError):  # previous claim died while still armed
            self.arm()
        self.assertFalse(self.fail(RepairProviderUncertain('provider turn failed'))[0])
        self.assertEqual(self.history()[0]['outcome'], 'unconfirmed')
        with self.assertRaises(ModelError):
            self.arm()

    def test_same_envelope_and_budget_and_first_cause(self):
        self.arm()
        first = self.fail(MatchedProviderTurnFailed('provider turn failed'))[1]
        with self.assertRaises(ModelError):
            self.arm(digest='b'*64)
        self.arm()
        retry, cause = self.fail(MatchedProviderTurnFailed('provider turn failed'))
        self.assertFalse(retry)
        self.assertEqual(cause, first)
        self.assertEqual([x['cause'] for x in self.history()], ['provider_turn_failed']*2)
        with self.assertRaises(ModelError):
            self.arm()

    def test_previous_save_or_old_format_never_rearms(self):
        self.db.execute("INSERT INTO memory_source_draft_checkpoints VALUES ('job',?)",
                        (json.dumps({'frozen_dispatch': self.digest,'accepted':[],
                                     'feedback':[],'context_ids':[]}),))
        self.assertFalse(self.fail(MatchedProviderTurnFailed('provider turn failed'))[0])
        with self.assertRaises(ModelError):
            self.arm()
        self.db.execute("UPDATE memory_capture_jobs SET extracted_ids='[1]'")
        self.assertFalse(self.fail(MatchedProviderTurnFailed('provider turn failed'))[0])

    def native_error(self, operation='construct', extra=(), items=(), status='failed', raised=None):
        terminal = ('turn/completed', {'threadId':'thread','turn':{
            'id':'turn','status':status,'items':list(items),'error':{'codexErrorInfo':'other'}}})
        process = SimpleNamespace(poll=lambda:None)
        class Wire:
            def __init__(self):
                self.process = process
            def call(self, method, params):
                assert method=='turn/start' and params['threadId']=='thread'
                return {'turn':{'id':'turn'}}
            def events(self):
                yield from extra
                if raised is not None:
                    raise raised
                if status!='no_completion':
                    yield terminal
        session = Session(Wire(), None, ())
        session.process = process
        session.thread_id = 'thread'
        try:
            session.turn({'operation':operation}, {})
        except Exception as error:
            return error
        self.fail('fixture must fail in the real Session.turn parser')

    def worker_fail(self, error):
        queue = CaptureQueue.__new__(CaptureQueue)
        @contextmanager
        def txn(**_):
            self.db.execute('BEGIN IMMEDIATE')
            try:
                yield self.db
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
        queue.store = SimpleNamespace(transaction=txn)
        queue._max_attempts = 3
        queue._assert_owned = lambda db, claim: self.assertEqual(
            db.execute("SELECT lease_token FROM memory_capture_jobs WHERE id='job'").fetchone()[0],
            claim.token)
        queue._time = lambda after_seconds=0: str(after_seconds)
        queue.get = lambda _: self.db.execute(
            "SELECT status,error FROM memory_capture_jobs WHERE id='job'").fetchone()
        job = SimpleNamespace(id='job',phase='extract',attempts=1,event_id='event')
        return queue._fail(SimpleNamespace(job=job,token='claim'),error)

    def test_real_runner_to_queue_initial_failed_allows_bounded_reclaim(self):
        self.arm()
        error = self.native_error()
        self.assertIs(type(error),MatchedProviderTurnFailed)
        self.assertEqual(self.worker_fail(error),('pending','MatchedProviderTurnFailed: provider turn failed'))
        self.db.execute("UPDATE memory_capture_jobs SET status='running',lease_token='claim'")
        self.arm()
        self.assertEqual(len(self.history()),2)
        self.db.execute('BEGIN IMMEDIATE')
        self.db.execute("INSERT INTO example_published VALUES ('job')")
        close_frozen_dispatch(self.db,'job')
        self.db.execute("UPDATE memory_capture_jobs SET phase='done',status='completed',extracted_ids='[1]'")
        self.db.commit()
        self.assertEqual(self.db.execute('SELECT count(*) FROM example_published').fetchone()[0],1)
        with self.assertRaises(ModelError):
            self.arm()

    def test_verifier_or_repair_and_draft_seen_fail_closed_in_real_runner(self):
        final = {'type':'agentMessage','phase':'final_answer','id':'item','text':'{}'}
        seen = ('item/completed',{'threadId':'thread','turnId':'turn','item':final})
        started = ('item/started',{'threadId':'thread','turnId':'turn','item':final})
        delta = ('item/agentMessage/delta',{'threadId':'thread','turnId':'turn','delta':'{'})
        for kwargs in [{'operation':'verify'},{'operation':'repair'}, {'extra':(seen,)},
                       {'extra':(started,)},{'extra':(delta,)},{'items':(final,)},{'status':'interrupted'}]:
            with self.subTest(kwargs=kwargs):
                self.assertIs(type(self.native_error(**kwargs)),RepairProviderUncertain)

    def test_worker_does_not_schedule_unknown_after_arm(self):
        self.arm()
        for raised in (TimeoutError('timeout'),EOFError('eof')):
            self.assertIs(self.native_error(raised=raised),raised)
        error = self.native_error(status='no_completion')
        self.assertNotIsInstance(error,MatchedProviderTurnFailed)
        status,_=self.worker_fail(error)
        self.assertEqual(status,'failed')
        self.assertEqual(self.history()[0]['outcome'],'unconfirmed')
        with self.assertRaises(ModelError):
            self.arm()

    def test_worker_frozen_failed_reclaim_partial_is_terminal_and_retains_attempts(self):
        self.partial_worker_scenario(frozen=True)

    def test_worker_regular_partial_still_allows_normal_resume(self):
        self.partial_worker_scenario(frozen=False)

    def partial_worker_scenario(self, *, frozen):
        if frozen:
            self.arm()
            error = self.native_error()
            self.assertEqual(self.worker_fail(error)[0], 'pending')
            self.db.execute("UPDATE memory_capture_jobs SET status='running',lease_token='claim'")
            self.arm()
        staged = SimpleNamespace(id='draft')
        db = self.db
        db.row_factory = sqlite3.Row
        @contextmanager
        def txn(**_):
            if db.in_transaction:
                yield db
                return
            db.execute('BEGIN IMMEDIATE')
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
        queue = CaptureQueue.__new__(CaptureQueue)
        queue.store = SimpleNamespace(transaction=txn)
        queue._assert_owned = lambda connection, claim: self.assertEqual(
            connection.execute("SELECT lease_token FROM memory_capture_jobs WHERE id='job'").fetchone()[0],
            claim.token)
        queue._max_attempts=3
        queue._time=lambda after_seconds=0: str(after_seconds)
        queue.get=lambda _: db.execute("SELECT status FROM memory_capture_jobs WHERE id='job'").fetchone()[0]
        worker = ThoughtWorker.__new__(ThoughtWorker)
        worker.queue = queue
        worker.claim_bound_source_extractor_factory = None
        worker.enqueue_changed = lambda rows: None
        worker.engine = SimpleNamespace(
            _source_packet=lambda _: (None,'event','origin',None,None),
            reusable_source_thoughts=lambda *_: [],
            publish_source_drafts=lambda *_args,**_kwargs: [staged],
            thoughts=SimpleNamespace(get=lambda _:staged),
            _basis=lambda row:{'thought_id':row.id},_emit=lambda *_args,**_kwargs:None)
        staged.bases=[]
        resumes=[]
        @contextmanager
        def extractor(_event, _claim):
            def extract(*_):
                raise SourceDraftRepairPending('draft needs review',['draft'],['feedback'])
            def resume(*_):
                resumes.append(True)
                return []
            yield SimpleNamespace(extract=extract,resume=resume)
        worker._source_extractor=extractor
        worker._load_source_draft_checkpoint=lambda _: ([],[staged],['feedback'])
        replay=SimpleNamespace(confirm=lambda:None,clear=lambda *_:None)
        claim=SimpleNamespace(job=SimpleNamespace(id='job',phase='extract',attempts=1,
                              event_id='event',extracted_ids=[]),token='claim')
        worker._process_source_claim(claim,'event',[],replay,resumed=False)
        if frozen:
            self.assertEqual(queue.get('job'),'failed')
            self.assertEqual([x['outcome'] for x in self.history()],['matched_failed','partial'])
            state=frozen_checkpoint(db,'job')
            self.assertEqual(state['frozen_dispatch'],self.digest)
            self.assertEqual(state['dispatch_history'][0]['cause'],'provider_turn_failed')
            self.assertEqual(state['accepted'],[{'thought_id':'draft'}])
            self.assertEqual(db.execute("SELECT error FROM memory_capture_jobs").fetchone()[0],
                             'MatchedProviderTurnFailed: provider turn failed')
            with self.assertRaisesRegex(ValueError,'not manually redispatched'):
                queue.retry('job')
            def no_new_provider():
                self.fail('frozen partial must not launch a new provider')
            with self.assertRaisesRegex(ModelError,'requires explicit recovery'):
                FrozenSingleSource(worker.engine,no_new_provider).resume('event',[],[staged],['feedback'])
            self.assertEqual(frozen_checkpoint(db,'job'),state)
            return
        self.assertEqual(queue.get('job'),'pending')
        self.assertIsNone(frozen_checkpoint(db,'job'))
        self.assertEqual(queue.retry('job'),'pending')
        self.assertEqual(db.execute("SELECT phase FROM memory_capture_jobs").fetchone()[0],'partial_source')
        db.execute("UPDATE memory_capture_jobs SET status='running',lease_token='claim'")
        claim.job.phase='partial_source'; claim.job.extracted_ids=['draft']
        worker._process_source_claim(claim,'event',[],replay,resumed=True)
        self.assertEqual(resumes,[True])
        self.assertEqual(queue.get('job'),'completed')
        self.assertEqual(db.execute("SELECT count(*) FROM memory_source_draft_checkpoints").fetchone()[0],0)
