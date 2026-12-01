"""The graph distinguishes repeats, dependencies, and question origin."""
import unittest

from prototypes.assertion_memory.processing_provenance import attach_repeat_source, publish_grounded_links
from prototypes.assertion_memory.queue import CaptureQueue
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_graph import export_graph
from prototypes.assertion_memory.thought_store import ThoughtStore


class ProcessingProvenanceGraphTest(unittest.TestCase):
    def test_repeat_readback_does_not_change_pinned_basis_or_session_membership(self):
        with MemoryStore(':memory:') as memory:
            store, queue = ThoughtStore(memory), CaptureQueue(memory)
            one = queue.capture_event('s1', 'turn1', 'The paper arrived.', source='fixture')
            two = queue.capture_event('s2', 'turn2', 'The paper arrived.', source='fixture')
            base = store.publish(one.prompt, bases=[{'event_id': one.id}])
            attach_repeat_source(store, base, {'event_id': two.id, 'span': {'start': 0, 'end': len(two.prompt)}})
            graph = export_graph(store)
            node = graph['nodes'][0]
            self.assertEqual(node['thought_ref']['version'], 1)
            self.assertEqual(node['session_ids'], ['s1'])
            self.assertEqual([item['episode_id'] for item in node['evidence_refs']], [one.id])
            self.assertEqual([item['episode_id'] for item in node['repeat_source_refs']], [two.id])
            self.assertEqual({item['id'] for item in graph['episodes']}, {one.id, two.id})
            self.assertEqual(export_graph(store, session_id='s1')['nodes'][0]['repeat_source_refs'], [])
            self.assertEqual(export_graph(store, session_id='s2')['nodes'], [])
            self.assertEqual(graph['edges'], [])

    def test_history_separates_lineage_and_derivation_and_deduplicates_projection(self):
        with MemoryStore(':memory:') as memory:
            store = ThoughtStore(memory)
            origin = store.publish('An order was placed.')
            evidence = store.publish('The expected date is tomorrow.')
            answer = store.publish('The order arrives tomorrow.', bases=[
                {'thought_id': evidence.id, 'version': evidence.version}])
            publish_grounded_links(store, answer, question_origin=(origin.id, origin.version))
            store.connect(answer.id, origin.id, 'relevant')
            kinds = {edge['relation_type']: edge for edge in export_graph(store)['edges']}
            self.assertEqual(set(kinds), {'lineage', 'semantic', 'derivation'})
            self.assertEqual(len(export_graph(store)['edges']), 3)
            self.assertTrue(kinds['lineage']['is_current'])
            self.assertEqual(kinds['lineage']['target_ref']['thought_id'], origin.id)

            store.publish('The order was amended.', thought_id=origin.id, expected_version=origin.version)
            store.publish('The expected date is next week.', thought_id=evidence.id, expected_version=evidence.version)
            current = export_graph(store)
            kinds = {edge['relation_type']: edge for edge in current['edges']}
            self.assertEqual(set(kinds), {'semantic', 'derivation'})
            self.assertFalse(kinds['semantic']['is_current'])
            self.assertTrue(kinds['derivation']['is_current'])
            self.assertFalse(kinds['derivation']['target_is_current'])

            history = export_graph(store, include_history=True)
            lineage = next(edge for edge in history['edges'] if edge['relation_type'] == 'lineage')
            self.assertFalse(lineage['is_current'])
            self.assertEqual(lineage['target_ref']['version'], origin.version)
