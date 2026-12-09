from contextlib import contextmanager
from unittest import TestCase

from ..capture_question_research import prepare_assertion
from ..model import ModelError
from ..processing_provenance import repeat_sources
from ..queue import CaptureQueue
from ..storage import MemoryStore
from ..thought_service import ThoughtService


class UnifiedProcessingTest(TestCase):
    def setUp(self):
        self.db = self.enterContext(MemoryStore(':memory:'))
        self.service = ThoughtService(self.db)
        self.queue = CaptureQueue(self.db)
        self.pos = 0

    def event(self, text, session='chat'):
        self.pos += 1
        return self.queue.capture_event(session, str(self.pos), text,
                                        source='fixture://unified-processing',
                                        scope='public', position=self.pos)

    def basis(self, event):
        return dict(event_id=event.id, span={'start': 0, 'end': len(event.prompt)},
                    meaning=event.prompt)

    def publish_seed(self, text, event, *, inference=False):
        return self.service.thoughts.publish(text, origin=(
            {'kind': 'inference'} if inference else self.service.engine._source_packet(event)[2]),
            bases=[self.basis(event)], question='When does the first order arrive?',
            metadata={'verification': 'accepted'})

    def assertion(self, event, decision, *, verdict='same'):
        @contextmanager
        def cycle():
            test = self
            class Session:
                def research(self, research):
                    test.assertIsNotNone(research.assertion)
                    test.assertEqual(research.question, event.prompt)
                    result = research.search('order arrive')
                    for row in result['thoughts']:
                        research.read({'action': 'thought', 'id': row['id']})
                    research.seal()
                    return decision, research.envelope()

                def verify_target(self, envelope, text, target, draft, **kwargs):
                    test.assertTrue(kwargs['assertion'])
                    return verdict

                def verify_successor(self, envelope, text, draft, candidates, event_id, excerpt, **kwargs):
                    return None
            yield Session()

        return prepare_assertion(self.service.engine, event,
            ({'text': event.prompt, 'question': None}, [self.basis(event)]), cycle)

    def test_new_assertion_does_not_attempt_to_revise_a_missing_prior_version(self):
        event = self.event('The display stand is 18 cm tall.')
        self_test = self

        @contextmanager
        def cycle():
            class Session:
                def research(self, research):
                    self_test.assertIsNotNone(research.assertion)
                    return {'thoughts': [], 'needs_detail': None}, research.envelope()

                def revise_assertion(self, *args):
                    self_test.fail('A new assertion has no prior version to revise.')

            yield Session()

        plan = prepare_assertion(self.service.engine, event,
            ({'text': event.prompt, 'question': None}, [self.basis(event)]), cycle)
        self.assertIsNone(plan.target)
        actual = plan.commit()
        self.assertEqual((actual.text, actual.version), (event.prompt, 1))
        self.assertEqual(actual.origin['event_id'], event.id)
        self.assertTrue(any(all(b.get(k) == v for k, v in self.basis(event).items()) for b in actual.bases))

    def test_update_keeps_same_id_and_other_order_untouched(self):
        first = self.event('First paper order exists; its delivery date is unknown.')
        old = self.publish_seed(first.prompt, first)
        second = self.event('Second paper order exists; its delivery date is unknown.')
        other = self.publish_seed(second.prompt, second)
        update = self.event('The first paper order arrives on 3 December.')
        plan = self.assertion(update, {'target_id': old.id, 'thoughts': [], 'needs_detail': None})
        self.assertEqual(self.service.thoughts.get(old.id).version, 1)
        actual = plan.commit()
        self.assertEqual((actual.id, actual.version), (old.id, 2))
        self.assertEqual(self.service.thoughts.get(old.id, 1).text, old.text)
        self.assertEqual(self.service.thoughts.get(other.id), other)
        self.assertEqual(len(self.service.thoughts.list_thoughts()), 2)

    def test_assertion_offers_earlier_exact_referents_without_widening_dialogue(self):
        first = self.event('The blue gel pen trial took place near the checkout.')
        old = self.publish_seed(first.prompt, first)
        foreign = self.event('The blue gel pen trial took place elsewhere.', session='foreign')
        other = self.publish_seed(foreign.prompt, foreign)
        self.event('Unrelated note just before the update.')
        update = self.event('The blue gel pen trial belongs to the sales-floor report.')
        future = self.event('A later blue gel pen trial is planned.')
        later = self.publish_seed(future.prompt, future)
        test = self

        @contextmanager
        def cycle():
            class Session:
                def research(self, research):
                    test.assertNotIn(first.id, {
                        basis.get('event_id') for basis in research.bases
                    })
                    supplied = {row['thought_id']: row['version']
                                for row in research.support_candidates}
                    test.assertEqual(supplied, {old.id: old.version})
                    test.assertNotIn(other.id, research.thought_ids)
                    test.assertNotIn(later.id, research.thought_ids)
                    options = [fragment.option for fragment in research.catalog().fragments
                               if fragment.text in (first.prompt, update.prompt)]
                    return {'thoughts': [{'text': update.prompt, 'question': None,
                                         'support_fragments': sorted(set(options))}],
                            'needs_detail': None}, research.envelope()

                def verify(self, envelope, offered, *, question=None):
                    return ()

            yield Session()

        result = prepare_assertion(self.service.engine, update,
            ({'text': update.prompt, 'question': None}, [self.basis(update)]),
            cycle, context_limit=1).commit()
        self.assertNotEqual(result.id, old.id)
        self.assertEqual(self.service.thoughts.get(old.id), old)
        self.assertIn((old.id, old.version), {
            (edge['target_id'], edge['target_version'])
            for edge in self.service.thoughts.links(result.id)
            if edge['metadata']['kind'] == 'verified_thought_support'
        })

    def test_repeated_assertion_records_its_source_without_new_version(self):
        source = self.event('The first paper order arrives on 3 December.')
        old = self.publish_seed(source.prompt, source)
        repeat = self.event(source.prompt)
        plan = self.assertion(repeat, {'reuse_id': old.id})
        self.assertEqual(plan.commit(), old)
        self.assertEqual(plan.commit(), old)
        self.assertEqual([r['event_id'] for r in repeat_sources(self.service.thoughts, old.id)], [repeat.id])

    def test_wrong_candidate_does_not_overwrite_anything(self):
        source = self.event('The first paper order arrives on 3 December.')
        old = self.publish_seed(source.prompt, source)
        new = self.event('The second paper order arrives on 3 December.')
        result = self.assertion(new, {'reuse_id': old.id}, verdict='different').commit()
        self.assertNotEqual(result.id, old.id)
        self.assertEqual(self.service.thoughts.get(old.id), old)

    def test_old_answer_rejected_without_draft_can_complete_from_frozen(self):
        source = self.event('Paper for the first order arrives on 3 December.')
        wrong = self.publish_seed(source.prompt, source, inference=True)
        calls = []

        @contextmanager
        def cycle(_identity):
            class Session:
                def research(self, research):
                    self.research_state = research
                    research.thought_ids.add(wrong.id)
                    research.read({'action': 'thought', 'id': wrong.id})
                    research.seal()
                    return {'reuse_id': wrong.id}, research.envelope()

                def verify_target(self, *args, **kwargs):
                    calls.append('reject reuse')
                    return 'different'

                def complete_from_frozen(self, envelope, question):
                    calls.append('complete frozen')
                    self_test.assertTrue(self.research_state.selection.capture_reads_closed)
                    option = next(x.option for x in self.research_state.catalog().fragments
                                  if '3 December' in x.text)
                    return {'thoughts': [{'text': 'Paper arrives on 3 December.', 'question': None,
                                          'support_fragments': [option]}], 'needs_detail': None}

                def verify(self, envelope, offered, *, question=None):
                    calls.append('review')
                    return ()
            yield Session()

        self_test = self
        self.service.capture_query_cycle = cycle
        answer = self.service.query('On which date is the paper for order one delivered?',
                                    request_session_id='chat')
        self.assertTrue(answer['answer_accepted'])
        self.assertEqual(calls, ['reject reuse', 'complete frozen', 'review'])

    def test_automatic_question_reuse_links_the_exact_origin_not_dependency(self):
        first = self.event('The order is confirmed, but its delivery date is unknown.')
        saved = self.publish_seed(first.prompt, first, inference=True)
        referring = self.event('The first order is pending delivery.')
        origin = self.publish_seed(referring.prompt, referring)
        question = saved.question

        @contextmanager
        def cycle(_identity):
            class Session:
                def research(self, research):
                    research.thought_ids.add(saved.id)
                    research.read({'action': 'thought', 'id': saved.id})
                    research.seal()
                    return {'reuse_id': saved.id}, research.envelope()
            yield Session()

        self.service.capture_query_cycle = cycle
        alias = 'Already checked delivery wording?'
        from unittest.mock import patch
        with patch('prototypes.assertion_memory.thought_questions._now',return_value=first.recorded_at):
            self.service.thoughts.save_question_check(saved, alias, 'previous-check')
        with self.db.transaction() as db:
            before = db.execute('SELECT question,frontier,proofs FROM memory_thought_reuse_checks').fetchall()
        for exact in (question, alias):
            response = self.service.query(exact, scope='public', capture_bound=True,
                source_event_id=referring.id, source_thought=(origin.id, origin.version),
                request_session_id='chat', recorded_as_of=referring.recorded_at)
            self.assertTrue(response['answer_accepted'])
        with self.db.transaction() as db:
            self.assertEqual(db.execute('SELECT question,frontier,proofs FROM memory_thought_reuse_checks').fetchall(), before)
        links = self.service.thoughts.links(saved.id)
        self.assertEqual([(edge['target_id'], edge['target_version'], edge['metadata']['kind'])
                           for edge in links], [(origin.id, 1, 'generated_question_origin')])
        self.assertEqual(self.service.thoughts.direct_dependents(origin.id), [])

    def test_new_automatic_alias_records_exact_answer_without_creating_a_thought(self):
        first = self.event('The order is confirmed, but its delivery date is unknown.')
        saved = self.publish_seed(first.prompt, first, inference=True)
        referring = self.event('The first order is pending delivery.')
        origin = self.publish_seed(referring.prompt, referring)
        asked = 'Has anyone given a delivery date for the first order?'
        test = self

        @contextmanager
        def cycle(_identity):
            class Session:
                def research(self, research):
                    research.thought_ids.add(saved.id)
                    research.read({'action': 'thought', 'id': saved.id})
                    option = next(f.option for f in research.catalog().fragments if 'delivery date is unknown' in f.text)
                    research.seal()
                    return {'reuse_id': saved.id, 'needs_detail': None, 'thoughts': [
                        {'text': saved.text, 'question': None, 'support_fragments': [option]}
                    ]}, research.envelope()

                def verify_target(self, envelope, question, target, draft, **kwargs):
                    test.assertEqual((question,target['id'],target['version']),(asked,saved.id,saved.version))
                    return 'same'

                def verify(self, envelope, offered, *, question=None):
                    return ()
            yield Session()

        self.service.capture_query_cycle = cycle
        for _ in range(2):
            answer = self.service.query(asked, scope='public', capture_bound=True,
                source_event_id=referring.id, source_thought=(origin.id,origin.version),
                request_session_id='chat', recorded_as_of=referring.recorded_at)
            self.assertTrue(answer['answer_accepted'])
            self.assertEqual((answer['view_id'],answer['version_id']),(saved.id,saved.version))
        self.assertEqual(len(self.service.thoughts.versions(saved.id)), 1)
        expected_questions=sorted([asked,saved.question])
        self.assertEqual(self.service.thoughts.answered_questions(saved),expected_questions)
        from ..thought_graph import export_graph, version_node_id
        nodes={n['id']:n for n in export_graph(self.service.thoughts)['nodes']}
        self.assertEqual(nodes[version_node_id(saved.id,saved.version)]['answered_questions'],expected_questions)
        self.assertEqual(nodes[version_node_id(origin.id,origin.version)]['answered_questions'],[])
        self.assertEqual({x.id for x in self.service.thoughts.list_thoughts()},{saved.id,origin.id})
        links = self.service.thoughts.links(saved.id)
        self.assertEqual([(edge['target_id'],edge['target_version'],edge['metadata']['kind']) for edge in links],
                         [(origin.id,origin.version,'generated_question_origin')])

    def test_refresh_uses_frozen_material_and_keeps_target_identity(self):
        from ..processing_refresh import refresh_in_common_processing
        raw = self.event('The shipment initially had no arrival date.')
        dependency = self.publish_seed(raw.prompt, raw)
        before = self.service.thoughts.publish('The shipping notice lacks a delivery date.',
            origin={'kind': 'inference'}, question='What date should be in the shipping notice?',
            bases=[{'thought_id': dependency.id, 'version': 1}], metadata={'verification': 'accepted'})
        new_raw = self.event('The shipment arrives on 3 December.')
        changed = self.assertion(new_raw, {'target_id': dependency.id,
                                          'thoughts': [], 'needs_detail': None}).commit()
        test = self

        @contextmanager
        def cycle():
            class Session:
                def research(self, research):
                    test.assertIsNone(research.read({'action': 'search', 'query': 'unrelated material'}))
                    option = next(x.option for x in research.catalog().fragments if '3 December' in x.text)
                    body = {'thoughts': [{'text': 'The shipping notice should say 3 December.',
                             'question': None, 'support_fragments': [option]}], 'needs_detail': None}
                    research.seal()
                    return body, research.envelope()

                def verify(self, envelope, offered, *, refresh_causal_options):
                    test.assertTrue(refresh_causal_options)
                    test.assertEqual(set(refresh_causal_options), set(offered[0][1]['support_fragments']))
                    return ()

                def verify_target(self, envelope, question, target, draft, *, reuse=False):
                    return 'different' if reuse else 'same'
            yield Session()

        after = refresh_in_common_processing(self.service.engine, before, cycle)
        self.assertEqual((after.id, after.version), (before.id, 2))
        self.assertTrue(any(b.get('thought_id') == changed.id and b['version'] == 2 for b in after.bases))

    def test_backlog_uses_source_time_and_does_not_read_future_event(self):
        from ..thought_selection import ThoughtSelection
        old_event = self.event('The first paper order is confirmed.')
        trigger = self.event('The first paper order will arrive on 3 December.')
        future_event = self.event('The second order will arrive on 25 January.')
        # Publish both only after receiving the three source events.
        candidate = self.publish_seed(old_event.prompt, old_event, inference=True)
        future = self.publish_seed(future_event.prompt, future_event, inference=True)
        screen = dict(scope='public', session_id='chat', capture_bound=True,
                      recorded_as_of=trigger.recorded_at)
        source_view = ThoughtSelection(self.service.thoughts, **screen, source_time=True)
        self.assertEqual(source_view.get(candidate.id), candidate)
        self.assertIsNone(source_view.get(future.id))
        historical_view = ThoughtSelection(self.service.thoughts, **screen)
        self.assertIsNone(historical_view.get(candidate.id))

