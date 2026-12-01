"""Republishing a reviewed thought schedules only affected true dependents."""
import unittest

from prototypes.assertion_memory.processing_dependencies import enqueue_semantic_dependents
from prototypes.assertion_memory.processing_provenance import publish_grounded_links
from prototypes.assertion_memory.queue import CaptureQueue
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_processing_selection import processing_cohort
from prototypes.assertion_memory.thought_store import ThoughtConflict, ThoughtStore
from prototypes.assertion_memory.thought_worker_queue import ThoughtWorkQueue


class ProcessingDependenciesTest(unittest.TestCase):
    def setUp(self):
        self.memory = MemoryStore(':memory:')
        self.addCleanup(self.memory.close)
        self.store = ThoughtStore(self.memory)
        self.queue = ThoughtWorkQueue(CaptureQueue(self.memory))

    def test_actual_basis_enqueues_once_but_question_lineage_and_raw_history_do_not(self):
        original = self.store.publish('The date is unknown.')
        basis = {'thought_id': original.id, 'version': original.version}
        derived = self.store.publish('Schedule is pending.', question='Is the schedule definite?', bases=[basis])
        speech = self.store.publish('Schedule is pending.', question='Is the schedule definite?', bases=[basis],
                                    origin={'kind': 'source_interpretation'})
        linked = self.store.publish('Someone asked about the date.', question='Did someone ask?')
        publish_grounded_links(self.store, linked, question_origin=(original.id, original.version))
        updated = self.store.publish('The date is Friday.', thought_id=original.id,
                                     expected_version=original.version, bases=[basis])
        with processing_cohort(('fixture-session',)):
            self.assertEqual(enqueue_semantic_dependents(self.store, original, updated, work_queue=self.queue),
                             (derived.id,))
            self.assertEqual(enqueue_semantic_dependents(self.store, original, updated, work_queue=self.queue), ())
        self.assertIsNone(self.queue.get(original.id))
        self.assertIsNone(self.queue.get(linked.id))
        self.assertIsNone(self.queue.get(speech.id))
        task = self.queue.claim(thought_id=derived.id)
        self.assertEqual(task['action'], 'refresh')
        self.assertEqual(task['processing_session_ids'], ('fixture-session',))
        self.assertEqual(self.queue.causes(task), [['basis', original.id, updated.version]])

    def test_meaning_unchanged_does_not_enqueue_even_with_older_pinned_version(self):
        original = self.store.publish('The date is Friday.')
        dependent = self.store.publish('A confirmed date.', question='Is there a date?',
                                       bases=[{'thought_id': original.id, 'version': original.version}])
        revised = self.store.publish(original.text, thought_id=original.id, expected_version=original.version,
                                     metadata={'meaning_version': original.version, 'audit': True})
        self.assertEqual(revised.version, original.version + 1)
        self.assertEqual(enqueue_semantic_dependents(self.store, original, revised), ())
        self.assertIsNone(self.queue.get(dependent.id))

    def test_stale_cause_fails_and_outer_transaction_rolls_back_enqueued_receipt(self):
        original = self.store.publish('May.')
        parent = self.store.publish('Old deadline.', question='When?',
                                    bases=[{'thought_id': original.id, 'version': original.version}])
        revised = self.store.publish('June.', thought_id=original.id, expected_version=original.version)
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with self.memory.transaction(write=True):
                self.assertEqual(enqueue_semantic_dependents(self.store, original, revised), (parent.id,))
                raise RuntimeError('rollback')
        self.assertIsNone(self.queue.get(parent.id))
        self.store.publish('July.', thought_id=original.id, expected_version=revised.version)
        with self.assertRaises(ThoughtConflict):
            enqueue_semantic_dependents(self.store, original, revised)
        self.assertIsNone(self.queue.get(parent.id))
