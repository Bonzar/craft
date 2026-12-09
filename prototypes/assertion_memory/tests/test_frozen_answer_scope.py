"""Offline transport contract; semantic acceptance is in run_capture_quality_live."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest

from ..frozen_application_cycle import FrozenApplicationCycle
from ..frozen_source_envelope import FrozenSourceEnvelope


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
            self.assertIn('Do not volunteer which other attributes are unknown', request['instruction'])
            self.assertIn('sufficient grounded detail', request['instruction'])
            self.assertIn('the level of detail it calls for', request['instruction'])
            self.assertIn('relevant time and state qualifications', request['instruction'])
            self.assertNotIn('For a general identity question', request['instruction'])
            self.assertNotIn('supported roles, background', request['instruction'])
            self.assertNotIn('material identity detail', request['instruction'])
        self.assertNotIn('question', checked[1])
        self.assertNotIn('Do not volunteer', checked[1]['instruction'])
        self.assertIn('scope_mismatch for adjacent details', checked[0]['instruction'])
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


if __name__ == '__main__':
    unittest.main()
