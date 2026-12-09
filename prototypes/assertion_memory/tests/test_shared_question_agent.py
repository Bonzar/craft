from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from ..mcp_server import ServiceConfig
from ..queue import CaptureQueue
from ..storage import MemoryStore
from ..thought_service import ThoughtService
from ..thought_worker import ThoughtWorker


class SharedQuestionAgent(TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.path = str(Path(self.tmp) / 'base.sqlite3')
        self.db = self.enterContext(MemoryStore(self.path))
        self.queue = CaptureQueue(self.db)
        self.old = self.event('chat-a', 'older harmless voice', 0)
        self.context = self.event('chat-a', 'The gate is beside the clock.', 1)
        self.source = self.event('chat-a', 'The gate opens at seven.', 2)
        self.after = self.event('chat-a', 'The gate changed at eight.', 3)
        self.other = self.event('chat-b', 'The other gate opens at ten.', 0)
        self.private = self.event('chat-c', 'Private gate opens after noon.', 0, scope='private')
        self.excluded = self.event('chat-a', 'Excluded words are not evidence.', 4)
        with self.db.transaction(write=True) as c:
            c.execute("UPDATE memory_capture_jobs SET phase='excluded' WHERE event_id=?",
                      (self.excluded.id,))
        self.calls = []

    def event(self, sid, text, pos, scope='public'):
        return self.queue.capture_event(sid, f'm{pos}', text, source='fixture://shared-agent',
                                        scope=scope, position=pos)

    def paths(self):
        calls, source = self.calls, self.source
        @contextmanager
        def open_cycle(identity):
            class TestAgent:
                def research(self, search):
                    self.question = search.question
                    calls.append((identity, search.initial_context, search.selection.context))
                    if not search.initial_context:
                        candidates = search.read({'action': 'search', 'query': 'gate opens at seven'})
                        if source.id in candidates['sources']:
                            search.read({'action': 'source', 'id': source.id})
                    basis = search.catalog().fragments
                    selected = next(f.option for f in basis if 'at seven' in f.text)
                    search.seal()
                    return {'thoughts': [{'text': 'The gate opens at seven.', 'question': None,
                                          'support_fragments': [selected]}], 'needs_detail': None}, search.envelope()

                def verify(self, envelope, offered, *, question=None):
                    self_outer.assertEqual(question, self.question)
                    self_outer.assertIn('at seven', str(envelope.payload))
                    self_outer.assertEqual(len(offered), 1)
                    return ()

            yield TestAgent()
        self_outer = self
        return open_cycle

    @staticmethod
    def texts(context):
        return [''.join(f['text'] for f in record['fragments']) for record in context]

    def test_manual_without_chat_has_same_native_agent_and_scope(self):
        service = ThoughtService(self.db, capture_query_cycle=self.paths(), conversation_context_limit=1)
        r = service.query('At what time does the gate open?')
        self.assertTrue(r['answer_accepted'])
        self.assertEqual(self.calls[0][1], [])
        self.assertIsNone(self.calls[0][2]['scopes'])

    def test_post_bind_worker_failure_is_correlated_and_payload_free(self):
        import asyncio
        import json
        import sqlite3
        from unittest.mock import patch
        from .. import query_timing as timing
        from ..query_jobs import QueryJobs
        from ..thought_engine import ThoughtEngine

        marker = 'PRIVATE_FAILURE_SENTINEL_DO_NOT_LOG'
        cycle = self.paths()
        logs = []

        def query_worker(**arguments):
            with MemoryStore(self.path) as store:
                return ThoughtService(store, capture_query_cycle=cycle).query(**arguments)

        async def run():
            jobs = QueryJobs(self.path, query_worker, lambda **_: None)
            async with jobs.lifespan():
                result = await jobs(query=f'At what time does the gate open? {marker}',
                                    query_request_id=f'private-request-{marker}')
                while result['query_state'] in ('queued', 'running'):
                    await asyncio.sleep(.01)
                    result = await jobs(query_job_id=result['query_job_id'])
                return result

        with patch.object(timing, '_write_line', logs.append), patch.object(
                ThoughtEngine, '_publish', side_effect=sqlite3.OperationalError(
                    f'bad sink /private/{marker}.sqlite3 token={marker}')) as publish:
            result = asyncio.run(asyncio.wait_for(run(), timeout=10))
        self.assertEqual(result['query_state'], 'failed')
        self.assertEqual(result['answer_error']['code'], 'query_failed')
        self.assertNotIn('failure_phase', result)
        self.assertNotIn(marker, json.dumps(result))
        self.assertEqual(len(self.calls), 1)
        publish.assert_called_once()

        serialized = b''.join(logs)
        self.assertNotIn(marker.encode(), serialized)
        self.assertNotIn(b'OperationalError', serialized)
        rows = [json.loads(row) for row in logs]
        failure, = [e for e in rows if 'failure_phase' in e]
        self.assertEqual((failure['stage'], failure['status'],
                          failure['failure_phase'], failure['failure_category']),
                         ('answer', 'failed', 'commit_publish', 'storage'))
        self.assertEqual(failure['trace_id'], result['query_job_id'])
        self.assertIn('run_id', failure)
        self.assertTrue(any(r['stage'] == 'capture_bind_drafts' and r['status'] == 'ok'
                            and r['run_id'] == failure['run_id'] for r in rows))
        self.assertTrue(any(r['stage'] == 'job_total' and r['status'] == 'failed'
                            and r['trace_id'] == failure['trace_id'] for r in rows))

    def test_manual_chat_and_automatic_source_have_one_context_setting(self):
        self_cfg = ServiceConfig(db=self.path, provider='none', conversation_context_limit=1)
        service = self_cfg.service(self.db)
        service.capture_query_cycle = self.paths()
        raw_worker = ThoughtWorker(service.queue, service.engine, context_limit=self_cfg.conversation_context_limit)
        self.assertEqual([x.id for x in raw_worker._context(self.source)], [self.context.id])
        first = service.query('At what time does the gate open?', scope='public',
                              recorded_as_of=self.source.recorded_at, request_session_id='chat-a')
        self.assertTrue(first['answer_accepted'])
        self.assertEqual(self.texts(self.calls[0][1]), [self.source.prompt])
        self.assertNotIn('capture_session_id', self.calls[0][2])
        second = service.query('When is the gate open?', scope='public',
                               recorded_as_of=self.after.recorded_at, request_session_id='chat-a',
                               capture_bound=True, source_event_id=self.source.id)
        self.assertTrue(second['answer_accepted'])
        self.assertEqual(self.texts(self.calls[1][1]), [self.source.prompt, self.context.prompt])
        self.assertEqual([x['dialogue_context'] for x in self.calls[1][1]], ['trigger', 'preceding'])
        self.assertEqual(self.calls[1][2]['capture_session_id'], 'chat-a')

    def test_foreign_source_never_becomes_an_automatic_question_anchor(self):
        service = ThoughtService(self.db, capture_query_cycle=self.paths())
        with self.assertRaises(PermissionError):
            service.query('When does it open?', scope='public', request_session_id='chat-a',
                          recorded_as_of=self.after.recorded_at, capture_bound=True,
                          source_event_id=self.other.id)
        self.assertEqual(self.calls, [])

    def test_no_material_returns_notice_without_writing_a_thought(self):
        @contextmanager
        def checked(identity):
            class Cycle:
                def research(self, search):
                    search.seal()
                    return {'thoughts': [], 'needs_detail': None}, search.envelope()
            yield Cycle()

        service = ThoughtService(self.db, capture_query_cycle=checked)
        result = service.query('What is the wood species of the unreachable bench?')
        self.assertFalse(result['answer_accepted'])
        self.assertEqual(result['answer_metadata']['notice']['purpose'], 'knowledge_limit_notice')
        self.assertEqual(service.thoughts.list_thoughts(), [])

    def test_identical_followups_resolve_to_distinct_questions_in_one_agent_turn(self):
        from ..model import ModelError

        first = 'At what time does the gate in chat A open?'
        second = 'At what time does the other gate in chat B open?'
        stages = iter(((first, 'at seven', False), (second, 'at ten', True),
                       (second, 'at ten', False)))
        calls = []
        saved = []

        @contextmanager
        def checked(identity):
            class Cycle:
                def research(self, search):
                    resolved, expected, wrong_reuse = next(stages)
                    calls.append(search.question)
                    option = next(f.option for f in search.catalog().fragments if expected in f.text)
                    if wrong_reuse:
                        answer = search.selection.search_text('gate opens at seven', limit=10)
                        old = next(row for row in answer if row.text == 'The gate opens at seven.')
                        search.thought_ids.add(old.id)
                        search.read({'action': 'thought', 'id': old.id})
                        body = {'reuse_id': old.id, 'resolved_question': resolved}
                    else:
                        body = {'thoughts': [{'text': f'The gate opens {expected}.', 'question': None,
                                              'support_fragments': [option]}], 'needs_detail': None,
                                'resolved_question': resolved}
                    search.seal()
                    return body, search.envelope()

                def verify(self, envelope, offered, *, question=None):
                    return ()

            yield Cycle()

        service = ThoughtService(self.db, capture_query_cycle=checked, conversation_context_limit=2)
        for chat in ('chat-a', 'chat-b', 'chat-b'):
            args = dict(scope='public', recorded_as_of=self.excluded.recorded_at, request_session_id=chat)
            if len(calls) == 1:
                with self.assertRaisesRegex(ModelError, 'outside the admitted verified question'):
                    service.query('When does it open?', **args)
            else:
                saved.append(service.query('When does it open?', **args))
        self.assertEqual(calls, ['When does it open?'] * 3)
        self.assertTrue(all(row['answer_accepted'] for row in saved))
        first_row, second_row = [service.thoughts.get(row['view_id'], row['version_id']) for row in saved]
        self.assertEqual((first_row.question, second_row.question), ('When does it open?',) * 2)
        self.assertEqual((first_row.text, second_row.text), ('The gate opens at seven.', 'The gate opens at ten.'))

    def test_reviewer_reuses_paraphrase_but_falls_back_to_current_context(self):
        from ..frozen_craft_runner import research_decision

        a, b = 'When does the gate in chat A open?', 'What is opening time for the gate in chat B?'
        paraphrase = 'At what time can the gate in chat A be opened?'
        stages = iter(((a, 'at seven', False), (paraphrase, 'at seven', True), (b, 'at ten', True)))
        decisions = []
        outer = self

        @contextmanager
        def checked(identity):
            class Cycle:
                def research(self, search):
                    resolved, expected, reuse = next(stages)
                    option = next(f.option for f in search.catalog().fragments if expected in f.text)
                    old_id = None
                    if resolved == paraphrase:
                        # The generator proposes only the current draft. Even
                        # so, the independent reviewer gets the existing answer.
                        outer.assertEqual([x['questions'] for x in search.reuse_candidates], [['When does it open?']])
                    elif reuse:
                        old = next(row for row in search.selection.search_text('gate opens at seven', limit=10)
                                   if row.text == 'The gate opens at seven.')
                        old_id = old.id
                        search.thought_ids.add(old.id)
                        search.read({'action': 'thought', 'id': old.id})
                    body = research_decision({'reuse_id': old_id, 'target_id': None,
                                              'resolved_question': resolved, 'needs_detail': None,
                                              'thoughts': [{'text': f'The gate opens {expected}.',
                                                            'question': None, 'support_fragments': [option]}]})
                    search.seal()
                    return body, search.envelope()

                def verify_target(self, envelope, question, target, draft, *, reuse):
                    outer.assertTrue(reuse)
                    outer.assertEqual(target['question'], 'When does it open?')
                    decisions.append(question)
                    return 'same' if question == paraphrase else 'different'

                def verify(self, envelope, offered, *, question=None):
                    return ()

            yield Cycle()

        service = ThoughtService(self.db, capture_query_cycle=checked, conversation_context_limit=2)
        args = dict(scope='public')
        first = service.query('When does it open?', request_session_id='chat-a', **args)
        second_asked = 'And what time would that be?'
        second = service.query(second_asked, request_session_id='chat-a', **args)
        other = service.query('What time?', request_session_id='chat-b', **args)
        self.assertEqual(decisions, [paraphrase, b])
        self.assertEqual(first['answer'], second['answer'])
        self.assertNotEqual(first['answer'], other['answer'])
        self.assertEqual((first['view_id'], first['version_id']), (second['view_id'], second['version_id']))
        self.assertNotEqual(first['view_id'], other['view_id'])
        exact = service.thoughts.get(first['view_id'], first['version_id'])
        self.assertEqual(service.thoughts.answered_questions(exact), sorted(['When does it open?', second_asked]))
        self.assertEqual(len(service.thoughts.versions(exact.id)), 1)
        from ..thought_selection import ThoughtSelection
        visible = ThoughtSelection(service.thoughts, scope='public', recorded_as_of=None)
        found = next(row for row in visible.search_text(paraphrase) if row.id == exact.id)
        self.assertIn(paraphrase, visible.questions(found))
        private = ThoughtSelection(service.thoughts, scope='private')
        self.assertNotIn(exact.id, {row.id for row in private.search_text(paraphrase)})
        unscoped = ThoughtSelection(service.thoughts)
        self.assertNotIn(paraphrase, unscoped.questions(exact))
        self.assertIsNone(service.ready_query(paraphrase, scope='public'))

    def test_new_answer_cannot_publish_the_resolvers_broadened_question(self):
        import json

        asked = 'Who designed the gate?'
        broadened = 'What do we know about the gate beside the clock?'
        source = self.event('chat-design', 'Tess designed the gate beside the clock.', 0)
        outer = self

        @contextmanager
        def checked(identity):
            class Cycle:
                def research(self, search):
                    outer.assertEqual(search.question, asked)
                    option = next(f.option for f in search.catalog().fragments if source.prompt in f.text)
                    search.seal()
                    return ({'thoughts': [{'text': source.prompt, 'question': broadened,
                                           'support_fragments': [option]}], 'needs_detail': None,
                             'resolved_question': broadened}, search.envelope())

                def verify(self, envelope, offered, *, question=None):
                    records = json.loads(envelope.payload)['slots']['capture-question']
                    outer.assertEqual(records[0], {'role': 'question', 'text': asked})
                    outer.assertEqual(question, broadened)
                    return ()

            yield Cycle()

        service = ThoughtService(self.db, capture_query_cycle=checked)
        result = service.query(asked, scope='public', request_session_id='chat-design')
        card = service.thoughts.get(result['view_id'], result['version_id'])
        self.assertEqual(card.question, asked)
        self.assertEqual(service.thoughts.answered_questions(card), [asked])
        self.assertEqual(card.text, source.prompt)
        self.assertEqual({b['event_id'] for b in card.bases}, {source.id})
        self.assertIsNone(service.ready_query(broadened, scope='public'))

    def test_native_parent_label_does_not_turn_adjacent_fact_into_a_saved_answer(self):
        from contextlib import nullcontext
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from ..frozen_application_cycle import FrozenApplicationCycle
        from .test_frozen_answer_scope import coverage

        fact = '18 ноября 2026 года Аркадий обсуждал с Мирой подсветку зала.'
        gap = 'В источниках не сказано, кто такая Мира.'
        narrow, broad = 'Кто такая Мира?', 'Что известно про Миру?'
        source = self.event('parent-label-bias', fact, 0)
        ordinary = ThoughtService(self.db)
        fake_label = 'Origin shortcut: this card answers identity.'
        parent = ordinary.thoughts.publish(fact, question=fake_label,
            origin=ordinary.engine._source_packet(source)[2], bases=[{'event_id':source.id}],
            metadata={'verification':'accepted'})
        audit = []

        def author(request, **_):
            if request['operation'] == 'repair':
                objection, = request['objections']
                return {str(objection['slot']):{'thoughts':[{'text':fact, 'question':None,
                        'support_fragments':[objection['option']]}], 'needs_detail':None}}
            question = request['question']
            option = next(f['option'] for row in request['dialogue_context'] for f in row.get('fragments', ())
                          if fact in f['text'])
            return {'thoughts':[{'text':gap if question == narrow else fact, 'question':None,
                                'support_fragments':[option]}], 'needs_detail':None}

        def reviewer(request, **_):
            question = request['question']
            records = request['snapshot']['slots']['capture-question']
            cue = any(fake_label in row.get('questions', ()) or row.get('dialogue_context') == 'trigger'
                      for row in records)
            audit.append((request['operation'], question, cue))
            if request['operation'] == 'verify_target':
                target = request['target']
                if target['text'] != fact or (question == narrow and not cue):
                    return {'verdict':'different','answer_coverage':[]}
                option = next(f['option'] for row in records for f in row.get('fragments', ()) if f['text'] == fact)
                return {'verdict':'same','answer_coverage':[
                    coverage('supported', 'Кто такая Мира' if question == narrow else 'Что известно', fact, option, fact)]}
            item = request['offered'][0][1]
            option = item['support_fragments'][0]
            if question == narrow and item['text'] == gap and cue:
                return {'accepted':[],'answer_coverage':[],'objections':[
                    {'slot':0,'option':option,'reason':'scope_mismatch','repair_hint':'Use nominated fact.'}]}
            binding = (coverage('explicit_gap','Кто такая Мира',gap,option,'с Мирой')
                       if item['text'] == gap else
                       coverage('supported','Кто такая Мира' if question == narrow else 'Что известно',fact,option,fact))
            return {'accepted':[0],'objections':[],'answer_coverage':[binding]}

        def cycle(_):
            return FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace(turn=author)),
                                          lambda: nullcontext(SimpleNamespace(turn=reviewer)))

        service = ThoughtService(self.db, capture_query_cycle=cycle)
        args = {'scope':'public','request_session_id':'parent-label-bias'}
        automatic = service.query(narrow, capture_bound=True, source_event_id=source.id,
            source_thought=(parent.id,parent.version), recorded_as_of=datetime.now(timezone.utc).isoformat(), **args)
        parent_questions = service.thoughts.answered_questions(parent)
        self.assertEqual(automatic['answer'], gap, (audit, parent_questions))
        self.assertNotEqual(automatic['view_id'], parent.id)
        self.assertNotIn(narrow, parent_questions)
        saved = service.thoughts.get(automatic['view_id'], automatic['version_id'])
        self.assertEqual(saved.question, narrow)
        self.assertEqual({x['event_id'] for x in saved.bases if 'event_id' in x}, {source.id})
        open_known = service.query(broad, **args)
        self.assertEqual(open_known['answer'], fact)
        self.assertNotEqual(open_known['view_id'], saved.id)
        self.assertTrue(all(not cue for _, _, cue in audit))

    def test_native_automatic_and_direct_anchors_save_a_narrow_gap_separate_from_dated_fact(self):
        from contextlib import nullcontext
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from ..frozen_application_cycle import FrozenApplicationCycle
        from .test_frozen_answer_scope import coverage

        fact = '18 ноября 2026 года Аркадий обсуждал с Мирой подсветку зала.'
        gap = 'В источниках не сказано, кто такая Мира.'
        narrow, broad = 'Кто такая Мира?', 'Что известно про Миру?'
        source = self.event('anchored-gap', fact, 0)
        ordinary = ThoughtService(self.db)
        parent = ordinary.thoughts.publish(fact, origin=ordinary.engine._source_packet(source)[2],
                                           bases=[{'event_id': source.id}],
                                           metadata={'verification': 'accepted'})
        checked = []

        def draft(request, **_):
            question = request['question']
            option = next(fragment['option'] for row in request['dialogue_context']
                          for fragment in row.get('fragments', ()) if fact in fragment['text'])
            text = gap if question == narrow else fact
            return {'thoughts': [{'text': text, 'question': None, 'support_fragments': [option]}],
                    'needs_detail': None}

        def verify(request, **_):
            if request['operation'] == 'verify_target':
                return {'verdict': 'different', 'answer_coverage': []}
            checked.append(request['question'])
            item = request['offered'][0][1]
            option = item['support_fragments'][0]
            claim = (coverage('explicit_gap', 'Кто такая Мира', gap, option, 'с Мирой')
                     if request['question'] == narrow else coverage('supported', 'Что известно', fact, option, fact))
            return {'accepted':[0], 'objections':[], 'answer_coverage':[claim]}

        def cycle(_):
            return FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace(turn=draft)),
                                          lambda: nullcontext(SimpleNamespace(turn=verify)))

        service = ThoughtService(self.db, capture_query_cycle=cycle)
        args = dict(scope='public', request_session_id='anchored-gap')
        automatic = service.query(narrow, capture_bound=True, source_event_id=source.id,
                                  source_thought=(parent.id, parent.version),
                                  recorded_as_of=datetime.now(timezone.utc).isoformat(), **args)
        direct = service.query(narrow, **args)
        open_known = service.query(broad, **args)
        for result in (automatic, direct):
            self.assertTrue(result['answer_accepted'])
            self.assertEqual(result['answer'], gap)
            self.assertIn(narrow, result['thought']['questions'])
            self.assertIn(source.id, {ref.get('event_id') for ref in result['thought']['bases']})
        self.assertEqual(open_known['answer'], fact)
        self.assertNotIn(open_known['view_id'], (automatic['view_id'], direct['view_id']))
        self.assertEqual(checked, [narrow, narrow, broad])

    def test_legacy_alias_routes_but_does_not_certify_response_or_rewrite_reviewed_exact(self):
        import json
        from ..frozen_source_envelope import FrozenObjection

        narrow, broad = 'Who designed the gate?', 'What do we know about the gate?'
        statement = 'The gate opens at seven.'
        basic = ThoughtService(self.db)
        origin = basic.engine._source_packet(self.source)[2]
        card = basic.thoughts.publish(statement, origin=origin, bases=[{'event_id': self.source.id}],
                                      metadata={'verification': 'accepted'})
        for topic in (narrow, broad):
            basic.thoughts.save_answer_receipt(card, topic, topic, scopes=['public'])
        with self.db.transaction() as c:
            before = c.execute('SELECT question, proofs FROM memory_thought_reuse_checks ORDER BY question').fetchall()
            before = [tuple(row) for row in before]
        checked = []
        outer = self

        @contextmanager
        def cycle_factory(_):
            class Cycle:
                def research(self, search):
                    self.question = search.question
                    outer.assertIn(card.id, [item['thought_id'] for item in search.reuse_candidates])
                    option = next(f.option for f in search.catalog().fragments if statement in f.text)
                    self.option = option
                    search.seal()
                    return ({'thoughts': [{'text': statement, 'question': None,
                                          'support_fragments': [option]}], 'needs_detail': None,
                             # Even a broadened resolver proposal cannot replace original scope.
                             'resolved_question': broad},
                            search.envelope())

                def verify(self, envelope, slots, *, question=None):
                    first = json.loads(envelope.payload)['slots']['capture-question'][0]
                    outer.assertEqual(first['role'], 'question')
                    checked.append((first['text'], question))
                    if first['text'] == narrow:
                        return [FrozenObjection(0, self.option, 'no_requested_evidence',
                                                'The source reports opening time, not who designed it.')]
                    outer.assertEqual(question, broad)
                    return ()

                def verify_target(self, *args, **kwargs):
                    outer.fail('same still-valid exact text does not need an extra target turn')

            yield Cycle()

        service = ThoughtService(self.db, capture_query_cycle=cycle_factory, conversation_context_limit=8)
        args = dict(scope='public', request_session_id='chat-a')
        # Delivery history alone does not count as an audited ready-path proof.
        self.assertIsNone(service.ready_query(narrow, **args))
        self.assertIsNone(service.ready_query(broad, **args))
        rejected = service.query(narrow, **args)
        self.assertFalse(rejected['answer_accepted'])
        self.assertNotIn('view_id', rejected)
        self.assertEqual(rejected['answer_metadata']['notice']['purpose'], 'knowledge_limit_notice')
        accepted = service.query(broad, **args)
        self.assertEqual((accepted['view_id'], accepted['version_id']), (card.id, card.version))
        self.assertEqual(accepted['answer'], statement)
        self.assertEqual(checked, [(narrow, broad), (broad, broad)])
        self.assertEqual(len(service.thoughts.versions(card.id)), 1)
        with self.db.transaction() as c:
            after = c.execute('SELECT question, proofs FROM memory_thought_reuse_checks ORDER BY question').fetchall()
            self.assertEqual(before, [tuple(row) for row in after])

    def test_automatic_successor_keeps_prior_id_outside_recent_dialogue(self):
        from ..frozen_craft_runner import OUTPUT_SCHEMAS

        case = self
        scope, chat = 'public', 'chat-delivery'
        planned = self.event(chat, 'North ordered A4 from Elm. Reserve stock until arrival.', 0)
        old_question = 'When will North’s A4 order from Elm arrive?'
        later_question = 'Which day is Elm’s A4 shipment due at North?'
        verdict_calls = []

        @contextmanager
        def checked(identity):
            class Cycle:
                def research(self, search):
                    if search.question == old_question:
                        fragment = 'Reserve stock'
                        answer = 'Arrival for North’s A4 order from Elm is not specified.'
                    else:
                        fragment = 'December 3'
                        answer = 'The A4 shipment from Elm will arrive at North on December 3.'
                        case.assertNotIn('Reserve stock', ' '.join(case.texts(search.initial_context)))
                        case.assertEqual([candidate['questions'] for candidate in search.successor_candidates],
                                         [[old_question]])
                    option = next(f.option for f in search.catalog().fragments if fragment in f.text)
                    search.seal()
                    # Generator does not propose a target ID.
                    return {'thoughts': [{'text': answer, 'question': None, 'support_fragments': [option]}],
                            'needs_detail': None}, search.envelope()

                def verify(self, envelope, offered, *, question=None):
                    return ()

                def verify_successor(self, envelope, question, draft, candidates, source, excerpt):
                    case.assertIn('verify_successor', OUTPUT_SCHEMAS)
                    case.assertEqual(question, later_question)
                    case.assertIn('December 3', excerpt)
                    case.assertEqual(source, confirmed.id)
                    case.assertEqual(len(candidates), 1)
                    verdict_calls.append(candidates[0]['thought_id'])
                    return candidates[0]['thought_id']

            yield Cycle()

        service = ThoughtService(self.db, capture_query_cycle=checked, conversation_context_limit=1)

        def ask(question, event):
            return service.query(question, scope=scope, recorded_as_of=event.recorded_at,
                                 request_session_id=chat, capture_bound=True, source_event_id=event.id)

        first = ask(old_question, planned)
        self.event(chat, 'The east shelf has peel-off labels.', 1)
        noise = self.event(chat, 'The door handle is loose.', 2)
        # More than the ordinary question search's first page can share the
        # new wording without being eligible versions of the earlier answer.
        for i in range(28):
            service.engine.thoughts.publish(f'Index note {i}: {later_question}',
                question=later_question, origin={'kind': 'source_interpretation'},
                bases=[{'event_id': noise.id}])
        confirmed = self.event(chat, 'Elm confirmed that North’s A4 shipment arrives December 3.', 3)
        second = ask(later_question, confirmed)
        self.assertEqual(verdict_calls, [first['view_id']])
        self.assertEqual(first['view_id'], second['view_id'])
        self.assertEqual((first['version_id'], second['version_id']), (1, 2))
        self.assertEqual(second['thought']['questions'], [old_question])
        self.assertIn(confirmed.id, {b.get('event_id') for b in second['thought']['bases']})
