"""Unified assertion handling follows the existing source receipt ownership."""
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from prototypes.assertion_memory.capture_batch import run_next
from prototypes.assertion_memory.mcp_server import ServiceConfig
from prototypes.assertion_memory.thought_store import ThoughtConflict
from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
from prototypes.assertion_memory.tests import test_capture_batch as capture_fixture_module


class UnifiedSourceWiringTest(unittest.TestCase):
    def test_native_batch_prepares_before_writing_and_commits_as_a_unit(self):
        for fail_second in (False, True):
            with self.subTest(fail_second=fail_second):
                fixture = capture_fixture_module.CaptureBatchTest()
                fixture.setUp()
                try:
                    events = [row['event']['id'] for row in fixture.capture()['receipts']]
                    model_tasks = []
                    calls = []

                    def capture_cycle(_):
                        self.fail('native batch must not invoke standalone extraction')

                    def prepare(engine, event, verified_pair, cycle_factory, *, context_limit):
                        self.assertFalse(engine.store._writing)
                        self.assertTrue(callable(cycle_factory))
                        self.assertEqual(context_limit, fixture.config.conversation_context_limit)
                        self.assertEqual(verified_pair[0]['text'], event.prompt)
                        self.assertTrue(any(b['event_id'] == event.id for b in verified_pair[1]))
                        calls.append(('prepare', event.id))

                        def commit():
                            self.assertTrue(engine.store._writing)
                            self.assertEqual(calls[:2], [('prepare', identity) for identity in events])
                            calls.append(('commit', event.id))
                            if fail_second and event.id == events[1]:
                                raise ThoughtConflict('fixture stale target')
                            draft, bases = verified_pair
                            return engine.thoughts.publish(
                                text=draft['text'], origin=engine._source_packet(event)[2], bases=bases,
                            )

                        return SimpleNamespace(commit=commit)

                    with (
                        patch.object(ServiceConfig, 'components',
                                     lambda *_: (fixture.model(model_tasks), None, 'test')),
                        patch('prototypes.assertion_memory.capture_question_research.prepare_assertion', prepare),
                    ):
                        self.assertTrue(run_next(fixture.config, fixture.store, lambda: False,
                                                 capture_cycle=capture_cycle))
                        self.assertFalse(run_next(fixture.config, fixture.store, lambda: False,
                                                  capture_cycle=capture_cycle))

                    self.assertEqual(calls, [(step, identity) for step in ('prepare', 'commit')
                                            for identity in events])
                    self.assertEqual(fixture.status()[0], 'blocked' if fail_second else 'completed')
                    records = fixture.service.thoughts.list_thoughts()
                    self.assertEqual(len(records), 0 if fail_second else len(events))
                    self.assertEqual([fixture.service.queue.get(identity).status for identity in events],
                                     ['failed' if fail_second else 'completed'] * len(events))
                finally:
                    fixture.doCleanups()

    def test_standalone_assertion_reuses_or_updates_without_reopening_divider(self):
        for update in (False, True):
            with self.subTest(update=update):
                fixture = capture_fixture_module.CaptureBatchTest()
                fixture.setUp()
                try:
                    prior = fixture.service.thoughts.publish(
                        'Срок поставки неизвестен.', question='Когда поставка?',
                        origin={'kind': 'inference'}, bases=[],
                    )
                    event_id = fixture.service.capture_message(
                        position=1, **fixture.messages[0],
                    )['event']['id']
                    worker = TracedThoughtWorker(
                        fixture.service.queue, fixture.service.engine, lane='source',
                        capture_cycle=lambda _: self.fail('no real provider in this test'),
                        processing_session_ids=(fixture.session,),
                    )
                    event = fixture.service.queue.get_event(event_id)
                    with fixture.store.transaction(write=True) as db:
                        fixture.service.queue._scheduler_schema(db)
                    prepared = ({'text': event.prompt, 'question': None},
                                [{'event_id': event.id}])
                    extractor = SimpleNamespace(extract=lambda *_: [prepared])
                    calls = []

                    def prepare(engine, event, pair, cycle_factory, *, context_limit):
                        self.assertFalse(engine.store._writing)
                        self.assertEqual(pair, prepared)
                        calls.append('prepare')

                        def commit():
                            self.assertTrue(engine.store._writing)
                            calls.append('commit')
                            if not update:
                                return prior
                            return engine.thoughts.publish(
                                'Поставку перенесли на 5 декабря.', question=prior.question,
                                origin=prior.origin, thought_id=prior.id, expected_version=prior.version,
                                bases=[{'event_id': event.id}],
                            )

                        return SimpleNamespace(commit=commit)

                    with (
                        patch.object(worker, '_source_extractor', return_value=nullcontext(extractor)),
                        patch.object(worker, 'enqueue_dependents', wraps=worker.enqueue_dependents) as dependents,
                        patch('prototypes.assertion_memory.capture_question_research.prepare_assertion', prepare),
                    ):
                        claim = worker._claim_source()
                        result = worker._source(claim)

                    self.assertEqual(calls, ['prepare', 'commit'])
                    self.assertEqual(result.status, 'completed', result.error)
                    self.assertEqual(result.extracted_ids, [prior.id])
                    current = fixture.service.thoughts.get(prior.id)
                    self.assertEqual(current.version, 2 if update else 1)
                    self.assertIsNone(worker.work.get(prior.id))
                    if update:
                        dependents.assert_called_once_with([current])
                    else:
                        dependents.assert_not_called()
                finally:
                    fixture.doCleanups()
