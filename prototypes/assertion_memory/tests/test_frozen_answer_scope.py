"""Offline transport contract; semantic acceptance is in run_capture_quality_live."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest

from ..frozen_application_cycle import FrozenApplicationCycle
from ..frozen_single_source import FrozenSingleSource
from ..frozen_source_envelope import FrozenObjection, FrozenSourceEnvelope
from ..model import ModelError, SemanticUnavailable


class FrozenAnswerScope(unittest.TestCase):
    def test_question_and_answer_scope_reach_existing_native_roles_only(self):
        question = 'What is the missing serial number?'
        envelope = FrozenSourceEnvelope.bind('fixture', [('capture-question', [])])
        draft = {'thoughts': [{'text': 'The supplied evidence does not state the serial number.',
                               'question': None, 'support_fragments': [0]}], 'needs_detail': None}
        generated, checked = [], []

        def generator(request, *, tools, dispatch):
            generated.append(request)
            return draft

        def reviewer(request, *, tools, dispatch):
            self.assertEqual(tools, ())
            checked.append(request)
            return {'accepted': [0], 'objections': []}

        search = SimpleNamespace(question=question, envelope=lambda: envelope, seal=lambda: None,
                                 dispatch=lambda _: {'result': {'tools': []}})
        with FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace(turn=generator)),
                                    lambda: nullcontext(SimpleNamespace(turn=reviewer))) as cycle:
            cycle.research(search)
            cycle.complete_from_frozen(envelope, question)
            cycle.verify(envelope, [(0, draft['thoughts'][0])], question=question)
            cycle.verify(envelope, [(0, draft['thoughts'][0])])
        for request in [*generated, checked[0]]:
            self.assertEqual(request['question'], question)
            self.assertIn('Include every supported requested facet', request['instruction'])
            self.assertIn('can include a grounded relation or event and its supported timing', request['instruction'])
            self.assertIn('do not generalize a single occurrence', request['instruction'])
            self.assertIn('even when it is the only requested facet', request['instruction'])
            self.assertIn('not as proof of the missing value', request['instruction'])
            self.assertIn('No responsive evidence is the outcome only when neither', request['instruction'])
            self.assertIn('sufficient grounded detail', request['instruction'])
            self.assertIn('the level of detail it calls for', request['instruction'])
            self.assertIn('relevant time and state qualifications', request['instruction'])
            self.assertNotIn('For a general identity question', request['instruction'])
            self.assertNotIn('supported roles, background', request['instruction'])
            self.assertNotIn('material identity detail', request['instruction'])
        self.assertNotIn('question', checked[1])
        self.assertNotIn('No responsive evidence is the outcome', checked[1]['instruction'])
        self.assertIn('no_requested_evidence only when', checked[0]['instruction'])
        self.assertNotIn('no_requested_evidence', checked[1]['instruction'])
        self.assertIn('scope_mismatch for adjacent details', checked[0]['instruction'])
        self.assertIn('independently of factual support', checked[0]['instruction'])
        self.assertIn('first record marked question', checked[0]['instruction'])
        self.assertIn('must not change which information is requested', checked[0]['instruction'])
        self.assertNotIn('independently of factual support', checked[1]['instruction'])
        self.assertEqual(checked[0]['snapshot'], checked[1]['snapshot'])
        self.assertEqual(checked[0]['snapshot_sha256'], checked[1]['snapshot_sha256'])
        self.assertEqual(len(checked), 2)


    def test_followup_retains_generic_timing_and_referent_rules(self):
        text = 'Use the first state until the stated milestone.'
        questions = [{'slot': 0, 'questions': [{'question': 'When is the milestone expected?',
                                                'basis': 'the stated milestone'}]}]
        seen = []

        def generate(request, *, tools, dispatch):
            seen.append(request)
            return {'groups': questions}

        def review(request, *, tools, dispatch):
            seen.append(request)
            return {'edits': []}

        with FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace(turn=generate)),
                                    lambda: nullcontext(SimpleNamespace(turn=review))) as cycle:
            self.assertEqual(cycle.followup_questions([text]), questions)
        for request in seen:
            self.assertIn('ask about that timing separately', request['instruction'])
            self.assertIn('does not establish timing or certainty', request['instruction'])
            self.assertNotIn('decision, restriction, or reserve', request['instruction'])
        self.assertIn('standalone question asking what', seen[1]['instruction'])

    def test_overview_unknown_request_keeps_contract_without_a_seed_example(self):
        from ..overview_review import _UNKNOWN_RULES

        self.assertIn('exact unknown clause from the answer', _UNKNOWN_RULES)
        self.assertIn('stable gap_id', _UNKNOWN_RULES)
        self.assertIn('basis=lookup_required', _UNKNOWN_RULES)
        self.assertIn('query/limit or source_ids', _UNKNOWN_RULES)
        self.assertNotIn('approval-date', _UNKNOWN_RULES)
        self.assertNotIn('approval date and issuer', _UNKNOWN_RULES)


    def test_terminal_no_evidence_is_bound_to_answer_slot_and_offered_support(self):
        records = [{'role': 'source', 'text': 'The account mentions a second label.'},
                   {'role': 'context', 'text': 'Unrelated background.'}]
        envelope = FrozenSourceEnvelope.bind('fixture', [('turn', records)])
        catalog = SimpleNamespace(records=records, bases=[{} for _ in records], fragments=[
            SimpleNamespace(option=i, record_index=i) for i in range(len(records))])
        draft = {'text': 'It is mentioned in the account.', 'question': None,
                 'support_fragments': [0]}
        body = {'thoughts': [draft], 'needs_detail': None}
        checks = []
        engine = SimpleNamespace(_emit=lambda *a, **kw: checks.append(a[0]),
                                 _bind_constructed_drafts=lambda *a, **kw: self.fail('must not bind a card'))
        for question, answer_scope, option, hint, error in (
            ('What is the second label?', True, 0, 'Cited material only mentions it.', SemanticUnavailable),
            ('What is the second label?', True, 1, 'Cited material only mentions it.', ModelError),
            ('What is the second label?', True, 0, None, ModelError),
            ('What is the second label?', False, 0, 'Refresh must not discard the card.', ModelError),
            (None, False, 0, 'Extraction cannot use an answer verdict.', ModelError),
        ):
            with self.subTest(question=question, answer_scope=answer_scope, option=option, hint=hint):
                verify_calls = []
                def verify(current, slots, **kwargs):
                    verify_calls.append(kwargs)
                    return [FrozenObjection(0, option, 'no_requested_evidence', hint)]
                cycle = SimpleNamespace(verify=verify, repair=lambda *a, **kw: self.fail('must not repair'))
                adapter = FrozenSingleSource(engine, None)
                with self.assertRaises(error) as caught:
                    adapter.review(cycle, envelope, catalog, body, question=question, answer_scope=answer_scope)
                self.assertEqual(len(verify_calls), 1)
                self.assertEqual(getattr(caught.exception, 'empty_ground', False), error is SemanticUnavailable)
        self.assertEqual(checks, ['frozen_answer_no_requested_evidence'])

    def test_supported_partial_answer_keeps_normal_scope_repair(self):
        records = [{'role': 'source', 'text': 'An established result and neighboring material.'}]
        envelope = FrozenSourceEnvelope.bind('fixture', [('turn', records)])
        catalog = SimpleNamespace(records=records, bases=[{} for _ in records], fragments=[SimpleNamespace(option=0, record_index=0)])
        initial = dict(text='Result with unrelated details.', question=None, support_fragments=[0])
        corrected = dict(text='Established result.', question=None, support_fragments=[0])
        observed = []
        def verify(current, slots, **kwargs):
            observed.append(('verify', slots[0][1]['text']))
            return [FrozenObjection(0, 0, 'scope_mismatch', 'Drop unrelated clause.')] if len(observed) == 1 else []
        def repair(*args):
            observed.append(('repair',))
            return {0: {'thoughts': [corrected], 'needs_detail': None}}
        engine = SimpleNamespace(_emit=lambda *a, **kw: None,
                                 _bind_constructed_drafts=lambda rows, *a, **kw: (rows,))
        adapter = FrozenSingleSource(engine, None)
        self.assertEqual(adapter.review(SimpleNamespace(verify=verify, repair=repair), envelope, catalog,
                         {'thoughts': [initial], 'needs_detail': None}, question='What was the result?',
                         answer_scope=True), [corrected])
        self.assertEqual(observed, [('verify', initial['text']), ('repair',), ('verify', corrected['text'])])


    def test_existing_surrogate_requires_evidence_even_with_exact_question(self):
        question = 'What is the second label?'
        envelope = FrozenSourceEnvelope.bind('fixture', [('capture-question', [])])
        target = {'question': question, 'text': 'It is mentioned in the account.'}
        verified = []
        def reject(request, *, tools, dispatch):
            verified.append(request)
            return {'verdict': 'different'}
        with FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace(turn=lambda *a, **kw: None)),
                                    lambda: nullcontext(SimpleNamespace(turn=reject))) as cycle:
            cycle._envelope = envelope
            self.assertFalse(cycle.verify_exact_reuse(envelope, question, target))
            self.assertEqual(cycle.verify_target(envelope, question, target, {}, reuse=True), 'different')
        self.assertTrue(verified[0]['code_validation']['exact_question'])
        self.assertEqual(len(verified), 2, 'each already existing target review is still one turn')
        for request in verified:
            self.assertEqual(request['question'], question)
            self.assertNotIn('question', request['target'])
            self.assertIn('even if the saved question is identical', request['instruction'])
            self.assertIn('mentions the subject or gives adjacent material', request['instruction'])
            self.assertIn('previous answer exactly as it would be returned', request['instruction'])
            self.assertNotIn('same subject, including a paraphrase', request['instruction'])

    def test_exact_same_reviewed_prose_must_keep_dependencies_and_event_time(self):
        from ..capture_question_research import _keeps_current_answer_review

        original = SimpleNamespace(text='The result as discussed.', bases=[{'thought_id': 'A', 'version': 2}],
                                   metadata={'event_time': {'local_date': '2026-11-24', 'precision': 'day'}})
        draft = {'text': original.text, 'event_time': {'local_date': '2026-11-24', 'precision': 'day'}}
        self.assertTrue(_keeps_current_answer_review(original, draft, original.bases))
        self.assertFalse(_keeps_current_answer_review(original, draft, [{'thought_id': 'A', 'version': 3}]))
        self.assertFalse(_keeps_current_answer_review(original,
                         {**draft, 'event_time': {'local_date': '2026-11-25'}}, original.bases))
        self.assertFalse(_keeps_current_answer_review(original, {**draft, 'text': 'Something else.'}, original.bases))


if __name__ == '__main__':
    unittest.main()
