"""Unified assertion handling follows the existing source receipt ownership."""
import unittest
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from prototypes.assertion_memory.capture_batch import run_next
from prototypes.assertion_memory.thought_store import ThoughtConflict
from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
from prototypes.assertion_memory.tests import test_capture_batch as capture_fixture_module
from prototypes.assertion_memory.tests.test_source_window import Cycle, body, draft


class UnifiedSourceWiringTest(unittest.TestCase):
    def test_native_batch_prepares_before_writing_and_commits_as_a_unit(self):
        for fail_second in (False, True):
            with self.subTest(fail_second=fail_second):
                fixture = capture_fixture_module.CaptureBatchTest()
                fixture.setUp()
                try:
                    events = [row['event']['id'] for row in fixture.capture()['receipts']]
                    calls = []
                    cycle = Cycle(body(*(draft(row['text'], i) for i, row in enumerate(fixture.messages))))

                    @contextmanager
                    def capture_cycle(identity):
                        self.assertEqual(identity, events[0])
                        yield cycle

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

                    with patch('prototypes.assertion_memory.capture_question_research.prepare_assertion', prepare):
                        self.assertTrue(run_next(fixture.config, fixture.store, lambda: False,
                                                 capture_cycle=capture_cycle))
                        self.assertFalse(run_next(fixture.config, fixture.store, lambda: False,
                                                  capture_cycle=capture_cycle))

                    self.assertEqual(cycle.calls.count('construct'), 1)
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


class CurrentUtteranceGroundingTest(unittest.TestCase):
    @staticmethod
    def packet():
        from prototypes.assertion_memory.thought_support import prepare_support
        return prepare_support(
            [{'role': 'source', 'text': 'Подтвердили второй вариант.'},
             {'role': 'context', 'text': 'На складе 18 пачек. Второй вариант: две полки.'}],
            [{'event_id': 'current'}, {'event_id': 'previous'}],
        )

    @staticmethod
    def body(*choices):
        return {'needs_detail': None, 'thoughts': [
            {'text': 'Содержание мысли', 'question': None, 'support_fragments': list(options)}
            for options in choices
        ]}

    @staticmethod
    def review(cycle, catalog, result, *, question=None, answer_scope=False):
        from prototypes.assertion_memory.frozen_single_source import FrozenSingleSource
        engine = SimpleNamespace(_emit=lambda *a, **k: None,
                                 _bind_constructed_drafts=lambda drafts, *a, **k: (drafts, None))
        return FrozenSingleSource(engine, None).review(cycle, object(), catalog, result, question=question,
                                                        answer_scope=answer_scope)

    def test_context_only_slot_does_not_reach_reviewer_but_reference_resolution_does(self):
        seen = []
        cycle = SimpleNamespace(verify=lambda envelope, offered: seen.extend(offered) or ())
        result = self.review(cycle, self.packet(), self.body((1,), (0, 2)))
        self.assertEqual([slot[1]['support_fragments'] for slot in seen], [[0, 2]])
        self.assertEqual([draft['support_fragments'] for draft in result], [[0, 2]])

    def test_entirely_context_only_draft_uses_existing_contract_repair(self):
        from unittest.mock import Mock
        repair = Mock(return_value=self.body((0, 2)))
        cycle = SimpleNamespace(verify=lambda *_: (), repair_structure=repair)
        result = self.review(cycle, self.packet(), self.body((1,)))
        self.assertIn('current source', repair.call_args.args[2])
        self.assertEqual(result[0]['support_fragments'], [0, 2])

    def test_question_is_not_subject_to_current_utterance_anchor(self):
        from unittest.mock import Mock
        verify = Mock(return_value=())
        cycle = SimpleNamespace(verify=verify)
        result = self.review(cycle, self.packet(), self.body((1,)), question='Сколько пачек?', answer_scope=True)
        self.assertEqual(verify.call_args.kwargs, {'question': 'Сколько пачек?'})
        self.assertEqual(result[0]['support_fragments'], [1])

    def test_semantic_repair_cannot_replace_a_current_claim_with_old_context(self):
        from prototypes.assertion_memory.frozen_source_envelope import FrozenObjection
        from unittest.mock import Mock
        verify = Mock(side_effect=[(FrozenObjection(0, 0, 'scope_mismatch'),), ()])
        repair = Mock(return_value=self.body((0, 2)))
        cycle = SimpleNamespace(
            verify=verify, repair=lambda *_: {0: self.body((1,))}, repair_structure=repair,
        )
        envelope = SimpleNamespace(digest='frozen')
        from prototypes.assertion_memory.frozen_single_source import FrozenSingleSource
        engine = SimpleNamespace(_bind_constructed_drafts=lambda drafts, *a, **k: (drafts, None))
        result = FrozenSingleSource(engine, None).review(cycle, envelope, self.packet(), self.body((0,)))
        self.assertIn('current source', repair.call_args.args[2])
        self.assertEqual(repair.call_args.kwargs, {'slot': 0})
        self.assertEqual(result[0]['support_fragments'], [0, 2])
