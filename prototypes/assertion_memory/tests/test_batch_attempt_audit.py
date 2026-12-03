"""Durable, metadata-only audit joins native attempts without changing retry."""
from contextlib import contextmanager
from unittest.mock import patch

from prototypes.assertion_memory.capture_batch import fence_interrupted
from prototypes.assertion_memory.capture_batch_attempt import classify,current_batch_attempt
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_store import ThoughtVersionConflict
from . import test_atomic_batch_rollback_retry as fixture


class BatchAttemptAuditTest(fixture.BatchRollbackRetryTest):
    def audit_rows(self):
        with self.store.transaction() as db:
            return [tuple(row) for row in db.execute(
                "SELECT batch_id,attempt,stage,outcome,category,expected_version,observed_version "
                "FROM memory_capture_batch_attempt_events ORDER BY id")]

    def test_two_attempts_trace_joins_source_provider_and_preserves_local_conflict(self):
        keys=[]

        @contextmanager
        def runner(event_id):
            keys.append(current_batch_attempt())
            with self.runner(event_id) as cycle:
                yield cycle

        self.assertIsNone(current_batch_attempt())
        self.assertTrue(self.dispatch('version',capture_cycle=runner))
        self.assertTrue(self.dispatch(fresh_connection=True,capture_cycle=runner))
        self.assertIsNone(current_batch_attempt())
        self.assertEqual(keys,[(self.batch_id,1),(self.batch_id,2)])
        self.assertEqual(self.audit_rows(),[(self.batch_id,*tail) for tail in (
            (1,'dispatch','started',None,None,None),
            (1,'save','rolled_back','target_version',1,None),
            (1,'finalize','requeued','target_version',1,None),
            (2,'dispatch','started',None,None,None),
            (2,'save','published',None,None,None),
        )])
        self.assert_native_receipts()
        self.assertFalse(self.dispatch())
        self.assertEqual(len(self.audit_rows()),5)

    def test_permanent_save_failure_root_category_not_source_message_or_wrapper(self):
        self.assertTrue(self.dispatch('permanent'))
        self.assertEqual([r[1:] for r in self.audit_rows()],[
            (1,'dispatch','started',None,None,None),
            (1,'save','rejected','publication_conflict',None,None),
            (1,'finalize','blocked','publication_conflict',None,None),
        ])
        self.assertNotIn('sensitive-marker',str(self.audit_rows()))

    def test_recovery_unknown_and_blocked_do_not_invent_save_rollback(self):
        @contextmanager
        def killed(_):
            raise fixture.Interrupted()
            yield

        with self.assertRaises(fixture.Interrupted):
            self.dispatch(capture_cycle=killed)
        with MemoryStore(self.db) as reopened, reopened.transaction(write=True) as db:
            fence_interrupted(db)
            fence_interrupted(db)
        self.assertEqual([r[1:] for r in self.audit_rows()],[
            (1,'dispatch','started',None,None,None),
            (1,'recovery','unknown','dispatch_interrupted',None,None),
            (1,'recovery','blocked','dispatch_interrupted',None,None),
        ])

    def test_exact_version_fields_are_integers_only_and_error_text_is_never_read(self):
        class Sensitive(ThoughtVersionConflict):
            def __str__(self):
                self.fail('do not format private exception')   # pragma: no cover

        self.assertEqual(classify(Sensitive('private',kind='support_version',expected=2,observed=4)),
                         ('support_version',2,4))
        self.assertEqual(classify(Sensitive('private',kind='private',expected=True,observed='secret')),
                         ('version_conflict',None,None))

    def test_restart_after_save_preserves_witness_and_never_invents_unknown(self):
        from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
        normal=TracedThoughtWorker._run_source_group

        def commit_then_interrupt(worker,*args,**kwargs):
            normal(worker,*args,**kwargs)
            raise fixture.Interrupted()

        with patch.object(TracedThoughtWorker,'_run_source_group',commit_then_interrupt):
            with self.assertRaises(fixture.Interrupted):
                self.dispatch()
        self.assertEqual(len(self.saved()),2)
        with MemoryStore(self.db) as reopened, reopened.transaction(write=True) as db:
            fence_interrupted(db)
        self.assertEqual([r[1:] for r in self.audit_rows()],[
            (1,'dispatch','started',None,None,None),
            (1,'save','published',None,None,None),
            (1,'recovery','blocked','completion_fence_interrupted',None,None),
        ])
        self.assertFalse(self.dispatch())
