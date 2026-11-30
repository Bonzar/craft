"""The persisted source-thought pin reaches the existing hosted worker."""
import asyncio
from contextlib import nullcontext
from functools import partial
import json
from types import SimpleNamespace
import tempfile
import unittest
from pathlib import Path

from prototypes.assertion_memory.mcp_server import _query_with_connection
from prototypes.assertion_memory.query_jobs import QueryJobs, submit_published_thought_questions


class FollowupOriginQueueTests(unittest.TestCase):
    def test_enqueue_and_drain_preserve_exact_origin_and_legacy_compatibility(self):
        seen = []

        def query(*args, **kwargs):
            seen.append((args, kwargs))
            return {'answer_accepted': True}

        def cycle(event_id):
            self.assertEqual(event_id, 'event-a')
            return nullcontext(SimpleNamespace(followup_questions=lambda _: [
                {'questions': [{'question': 'Когда поставка?'}, {'question': 'Куда поставка?'}]},
            ]))

        with tempfile.TemporaryDirectory() as temporary:
            config = SimpleNamespace(
                db=str(Path(temporary) / 'test.sqlite3'),
                service=lambda _: SimpleNamespace(query=query),
            )
            thought = SimpleNamespace(id='thought-a', version=2, text='Заказ оформлен')
            event = SimpleNamespace(id='event-a', scope='scope-a', session_id='session-a',
                                    recorded_at='2026-11-30T12:00:00Z')
            submitted = asyncio.run(
                submit_published_thought_questions(config, thought, event, cycle, lambda _: None))
            self.assertEqual(
                asyncio.run(submit_published_thought_questions(
                    config, thought, event, lambda _: self.fail('duplicate enqueue'), lambda _: None)),
                submitted,
            )
            self.assertEqual(len(submitted), 2)
            worker = QueryJobs(config.db, partial(_query_with_connection, config, capture_bound=True), None)
            executed = set()
            for _ in submitted:
                key, arguments, _ = worker._claim()
                executed.add(key)
                self.assertEqual(json.loads(arguments)['source_thought'], ['thought-a', 2])
                worker._execute(key, arguments, queue_wait_ms=0)
                self.assertEqual(worker._read(key)['query_state'], 'completed')
            self.assertEqual(executed, set(submitted))
            self.assertEqual(sorted((args[0], kwargs) for args, kwargs in seen), [
                (question, {'capture_bound': True, 'request_session_id': 'session-a',
                            'source_event_id': 'event-a', 'source_thought': ('thought-a', 2)})
                for question in ('Когда поставка?', 'Куда поставка?')
            ])

            thought.version = 3
            next_version = asyncio.run(
                submit_published_thought_questions(config, thought, event, cycle, lambda _: None))
            self.assertEqual(len(next_version), 2)
            self.assertTrue(set(next_version).isdisjoint(submitted))
            for _ in next_version:
                key, arguments, _ = worker._claim()
                self.assertIn(key, next_version)
                self.assertEqual(json.loads(arguments)['source_thought'], ['thought-a', 3])
                worker._execute(key, arguments, queue_wait_ms=0)

            legacy_id, = worker._capture_jobs('capture-legacy', [
                {'query': 'legacy', 'scope': 'scope-a', 'source_event_id': 'event-a'},
            ])
            key, arguments, _ = worker._claim()
            self.assertEqual(key, legacy_id)
            worker._execute(key, arguments, queue_wait_ms=0)
            self.assertEqual(worker._read(key)['query_state'], 'completed')
            self.assertNotIn('source_thought', seen[-1][1])

    def test_origin_is_reserved_and_requires_a_capture_event(self):
        with self.assertRaisesRegex(ValueError, 'reserved'):
            asyncio.run(QueryJobs('unused', None, None)(query='q', source_thought=('thought-a', 1)))
        for kwargs in (
            {'source_event_id': 'event-a', 'source_thought': ('thought-a', 1)},
            {'capture_bound': True, 'source_thought': ('thought-a', 1)},
            {'capture_bound': True, 'source_event_id': 'event-a', 'source_thought': ('thought-a', True)},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, 'Question origin'):
                _query_with_connection(None, 'question', 'scope-a', **kwargs)
