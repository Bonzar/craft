import tempfile
import unittest

from prototypes.assertion_memory.processing_provenance import (
    attach_repeat_source, publish_grounded_links, repeat_sources,
)
from prototypes.assertion_memory.queue import CaptureQueue
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_store import ThoughtConflict, ThoughtStore, publication_guard


class ProcessingProvenanceTest(unittest.TestCase):
    @staticmethod
    def seed_raw(memory):
        CaptureQueue(memory)
        with memory.transaction(write=True) as db:
            db.execute('INSERT INTO memory_raw_events VALUES (?,?,?,?,?,?,?,?,?)',
                ('e', 's', 'turn', 'Paper comes Friday.', 'user', 'test', 'home', '2026-11-30', '{}'))

    def test_repeat_is_durable_idempotent_and_does_not_change_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + '/base.sqlite'
            basis = {'event_id': 'e', 'span': {'start': 0, 'end': 18}}
            with MemoryStore(path) as memory:
                self.seed_raw(memory)
                store = ThoughtStore(memory)
                thought = store.publish('Paper comes Friday.', thought_id='paper')
                self.assertEqual(repeat_sources(store, thought.id), ())
                self.assertTrue(attach_repeat_source(store, thought, basis))
                self.assertFalse(attach_repeat_source(store, thought, basis))
                self.assertEqual(store.versions(thought.id), [thought])
            with MemoryStore(path) as memory:
                store = ThoughtStore(memory)
                self.assertEqual(repeat_sources(store, 'paper')[0]['event_id'], 'e')
                self.assertEqual(store.versions('paper'), [thought])
                self.assertEqual(store.direct_dependents('paper'), [])
                store.publish('Paper now comes Monday.', thought_id='paper', expected_version=1)
                with self.assertRaises(ThoughtConflict):
                    attach_repeat_source(store, thought, basis)
                self.assertEqual(repeat_sources(store, thought.id), ())
                self.assertEqual(len(repeat_sources(store, thought.id, 1)), 1)

    def test_rejects_unpinned_spans_and_obeys_publication_guard(self):
        with MemoryStore(':memory:') as memory:
            self.seed_raw(memory)
            store = ThoughtStore(memory)
            thought = store.publish('A thought.')
            with self.assertRaises(ValueError):
                attach_repeat_source(store, thought, {'event_id': 'e'})
            with self.assertRaises(ValueError):
                attach_repeat_source(store, thought, {'event_id': 'e', 'span': {'start': 0, 'end': 100}})
            def deny(_):
                raise RuntimeError('lease lost')
            with publication_guard(deny), self.assertRaisesRegex(RuntimeError, 'lease lost'):
                attach_repeat_source(store, thought, {'event_id': 'e', 'span': {'start': 0, 'end': 10}})
            self.assertEqual(repeat_sources(store, thought.id), ())

    def test_evidence_and_question_origin_are_distinct_exact_links(self):
        with MemoryStore(':memory:') as memory:
            store = ThoughtStore(memory)
            source = store.publish('Order placed.')
            evidence = store.publish('Friday.')
            answer = store.publish('Paper comes Friday.', bases=[
                {'thought_id': evidence.id, 'version': evidence.version, 'span': {'start': 0, 'end': 6}},
            ])
            store.publish('Order amended.', thought_id=source.id, expected_version=source.version)
            first = publish_grounded_links(store, answer, question_origin=(source.id, source.version))
            self.assertEqual(publish_grounded_links(store, answer, question_origin=(source.id, source.version)), first)
            self.assertEqual(len(store.links()), 2)
            by_kind = {edge['metadata']['kind']: edge for edge in first}
            self.assertEqual(by_kind['verified_thought_support']['target_id'], evidence.id)
            self.assertEqual(by_kind['generated_question_origin']['target_version'], source.version)
            self.assertEqual(store.direct_dependents(source.id), [])
            self.assertEqual([row.id for row in store.direct_dependents(evidence.id)], [answer.id])

    def test_skips_self_edges_and_rolls_back_for_missing_origin(self):
        with MemoryStore(':memory:') as memory:
            store = ThoughtStore(memory)
            prior = store.publish('Paper date is unknown.')
            source = store.publish('Friday.')
            updated = store.publish('Paper comes Friday.', thought_id=prior.id, expected_version=1,
                bases=[{'thought_id': prior.id, 'version': prior.version},
                       {'thought_id': source.id, 'version': source.version}])
            with self.assertRaises(ThoughtConflict):
                publish_grounded_links(store, updated, question_origin=('absent', 1))
            self.assertEqual(store.links(), [])
            links = publish_grounded_links(store, updated, question_origin=(updated.id, updated.version))
            self.assertEqual(len(links), 1)
            self.assertEqual(links[0]['target_id'], source.id)


if __name__ == '__main__':
    unittest.main()
