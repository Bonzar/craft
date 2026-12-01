"""Offline checks of the acceptance assertions, not model or release tests."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from prototypes.assertion_memory.mcp_server import ServiceConfig
from prototypes.assertion_memory.processing_provenance import publish_grounded_links
from prototypes.assertion_memory.storage import MemoryStore

from run import load_fixture, matching_old_unknown, verify_final_state, visible_lineage


class RunnerChecks(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.path = Path(root) / 'harness-test.db'
        store = self.enterContext(MemoryStore(self.path))
        self.service = ServiceConfig(str(self.path), 'none').service(store)
        self.thoughts = self.service.thoughts
        self.identity = load_fixture()[0]['input_11']
        self.first = self.capture(0, 'Заказали 30 пачек бумаги А4 у Листа для Компуса.')
        self.last = self.capture(10, self.identity['text'])
        self.question = 'Когда поступит бумага А4 по этому заказу?'

    def capture(self, position, text):
        session = self.identity['session_id']
        return self.service.capture_message(
            session, f'{session}-{position:02}', self.identity['actor_id'], 'user', text, position,
            f'urn:assertion-memory-eval:{session}:{position}', self.identity['scope'],
        )['event']['id']

    def old(self):
        return self.thoughts.publish('Дата прибытия бумаги А4 пока не указана.', question=self.question,
                                     origin={'kind': 'inference'}, bases=[{'event_id': self.first}])

    def result(self, old=None):
        return self.thoughts.publish(
            'Бумага А4 поступит 3 декабря 2026 года.', question=self.question,
            origin={'kind':'inference'}, thought_id=old.id if old else None,
            expected_version=old.version if old else None,
            bases=[{'event_id': self.last,
                    'span': {'start': 0, 'end': len(self.identity['text'])}}],
        )

    def test_exact_manifest_and_pass_requires_same_id_history_and_basis(self):
        self.assertEqual(self.last, self.identity['event_id'])
        with self.assertRaisesRegex(RuntimeError, 'naturally saved'):
            matching_old_unknown(self.thoughts, self.first)
        old = self.old()
        self.assertEqual(matching_old_unknown(self.thoughts, self.first), old)
        current = self.result(old)
        self.assertEqual(verify_final_state(self.thoughts, old, self.first, self.last), current)
        self.result()
        with self.assertRaisesRegex(RuntimeError, 'duplicates'):
            verify_final_state(self.thoughts, old, self.first, self.last)

    def test_visible_lineage_is_read_from_graph_projection(self):
        old = self.old()
        source = self.thoughts.publish('Компания заказала бумагу А4.', origin={
            'kind':'source_interpretation', 'event_id':self.first,
        }, bases=[{'event_id': self.first}])
        self.assertFalse(visible_lineage(self.path))
        publish_grounded_links(self.thoughts, old, question_origin=(source.id, source.version))
        edge, = visible_lineage(self.path)
        self.assertEqual(edge['source_ref'], {'thought_id': old.id, 'version': old.version})
        self.assertEqual(edge['target_ref'], {'thought_id': source.id, 'version': source.version})
