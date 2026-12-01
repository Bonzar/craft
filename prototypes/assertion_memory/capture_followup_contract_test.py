from unittest import TestCase

from .capture_followup_contract import apply_edits, validate_questions
from .model import ModelError


def group(slot, question=None, basis=None):
    return {'slot': slot, 'questions': [] if question is None else [
        {'question': question, 'basis': basis}]}


class CaptureFollowupContractTest(TestCase):
    def test_questions_keep_own_final_thought_and_group_order(self):
        thoughts = ['Beta approved paper.', 'A5 moved.']
        a, b = group(0, 'Who is Beta?', 'Beta'), group(1, 'Where is A5?', 'A5')
        self.assertEqual(validate_questions({'groups': [b, a]}, thoughts), [a, b])
        self.assertEqual(validate_questions({'groups': [a, group(1)]}, thoughts), [a, group(1)])

    def test_stale_cross_slot_and_missing_groups_are_rejected(self):
        thoughts = ['Beta approved paper.', 'A5 moved.']
        for groups in (
            [group(0), group(1, 'Who is Beta?', 'Beta')],
            [group(0, 'Who is Alpha?', 'Alpha'), group(1)],
            [group(0), group(0)],
            [group(0)],
            [group(0), group(1), group(2)],
        ):
            with self.subTest(groups=groups), self.assertRaises(ModelError):
                validate_questions({'groups': groups}, thoughts)

    def test_more_than_ten_supported_questions_and_concrete_review(self):
        thought = 'Beta approved paper.'
        questions = [{'question': f'About Beta {i}?', 'basis': 'Beta'} for i in range(12)]
        self.assertEqual(validate_questions({'groups': [{'slot': 0, 'questions': questions}]},
                                            [thought])[0]['questions'], questions)
        initial = [{'slot': 0, 'questions': questions}]
        edit = {'slot': 0, 'index': 10, 'action': 'replace', 'question': 'Which paper?',
                'basis': 'paper', 'reason': 'clarify'}
        result = apply_edits(initial, {'edits': [edit]}, [thought])[0]['questions']
        self.assertEqual(result[:10], questions[:10])
        self.assertEqual(result[10], {'question': 'Which paper?', 'basis': 'paper'})
        self.assertEqual(result[11:], questions[11:])
        for bad in ([edit, edit], [{**edit, 'slot': 1}], [{**edit, 'basis': 'not present'}]):
            with self.assertRaises(ModelError):
                apply_edits(initial, {'edits': bad}, [thought])

    def test_cycle_applies_independent_review_without_a_second_model_pass(self):
        from contextlib import contextmanager

        from .frozen_application_cycle import FrozenApplicationCycle

        moments = []

        class Session:
            def __init__(self, name):
                self.name = name

            def seal_reads(self):
                moments.append(('sealed', self.name))

            def turn(self, request, *, tools, dispatch):
                self_outer.assertEqual(tools, ())
                denial = dispatch({'jsonrpc': '2.0', 'id': 17, 'method': 'tools/call',
                                   'params': {'name': 'frozen_capture', 'arguments': {}}})
                self_outer.assertIn('error', denial)
                op = request['operation']
                moments.append((op, self.name))
                if op == 'followup_draft':
                    return {'groups': [group(0, 'Who is Beta?', 'Beta'), group(1), group(2)]}
                self_outer.assertEqual(op, 'followup_verify')
                self_outer.assertEqual(request['draft'][1], group(1))
                self_outer.assertIn('separate open part on which it depends', request['instruction'])
                return {'edits': [{'slot': 1, 'index': None, 'action': 'add',
                                  'question': 'When does the replacement arrive?', 'basis': 'until the replacement arrives',
                                  'reason': 'missing_meaning'},
                                 {'slot': 2, 'index': None, 'action': 'add',
                                  'question': 'What makes a review independent?',
                                  'basis': 'depends on an independent review', 'reason': 'missing_meaning'}]}

        self_outer = self
        @contextmanager
        def opened(name):
            yield Session(name)

        with FrozenApplicationCycle(lambda: opened('generator'), lambda: opened('reviewer')) as cycle:
            answer = cycle.followup_questions([
                'Beta delivered paper.', 'The loan stays open until the replacement arrives.',
                'Whether the decision is contestable depends on an independent review.'])
        self.assertEqual(answer, [group(0, 'Who is Beta?', 'Beta'),
                                  group(1, 'When does the replacement arrive?', 'until the replacement arrives'),
                                  group(2, 'What makes a review independent?',
                                        'depends on an independent review')])
        self.assertEqual(moments, [('sealed', 'generator'), ('followup_draft', 'generator'),
                                   ('followup_verify', 'reviewer')])

    def test_capture_repair_gets_specific_feedback_and_only_bound_excerpt(self):
        from contextlib import nullcontext
        from .frozen_application_cycle import FrozenApplicationCycle
        from .frozen_source_envelope import FrozenSourceEnvelope

        source = 'After the first week, compare both displays with the prior layout.'
        envelope = FrozenSourceEnvelope.bind('test', [('event', [
            {'role': 'user', 'fragments': [{'option': 0, 'text': 'Move both displays.'},
                                          {'option': 1, 'text': source}]}])])
        calls = []
        case = self

        class Generator:
            def turn(self, request, *, tools, dispatch):
                calls.append(request['operation'])
                if request['operation'] == 'construct':
                    return {'thoughts': [], 'needs_detail': None}
                case.assertEqual(request['operation'], 'repair')
                case.assertEqual(tools, ())
                case.assertEqual(request['snapshot_sha256'], envelope.digest)
                case.assertEqual(request['objections'], [
                    {'slot': 0, 'option': 1, 'reason': 'missing_meaning',
                     'repair_hint': 'Preserve the planned comparison and its baseline.',
                     'frozen_excerpt': source}])
                return {'0': {'thoughts': [{'text': source, 'question': None,
                                            'support_fragments': [1]}], 'needs_detail': None}}

        class Reviewer:
            def turn(self, request, *, tools, dispatch):
                calls.append(request['operation'])
                case.assertEqual(tools, ())
                return {'accepted': [], 'objections': [
                    {'slot': 0, 'option': 1, 'reason': 'missing_meaning',
                     'repair_hint': 'Preserve the planned comparison and its baseline.'}]}

        with FrozenApplicationCycle(lambda: nullcontext(Generator()),
                                    lambda: nullcontext(Reviewer())) as cycle:
            cycle.construct(envelope)
            objections = cycle.verify(envelope, ((0, {'text': 'Move both displays.'}),))
            repaired = cycle.repair(envelope.digest, objections)
        self.assertEqual(repaired[0]['thoughts'][0]['text'], source)
        self.assertEqual(calls, ['construct', 'verify', 'repair'])

    def test_verifier_retries_only_bad_contract_with_same_frozen_input(self):
        from contextlib import nullcontext
        from prototypes.assertion_memory.frozen_application_cycle import FrozenApplicationCycle
        from prototypes.assertion_memory.frozen_source_envelope import FrozenSourceEnvelope
        from prototypes.assertion_memory.model import ModelError

        envelope = FrozenSourceEnvelope.bind('example', [('slot', [])])
        for corrected in ({'accepted': [0], 'objections': []}, {'accepted': [], 'objections': []}):
            with self.subTest(corrected=corrected):
                seen = []
                case = self

                class Generator:
                    def turn(self, request, **kwargs):
                        case.assertEqual(request['operation'], 'construct')
                        return {}

                class Reviewer:
                    def turn(self, request, *, tools, dispatch):
                        case.assertEqual(tools, ())
                        seen.append(request)
                        return {'accepted': [], 'objections': []} if len(seen) == 1 else corrected

                reviewer = Reviewer()
                with FrozenApplicationCycle(lambda: nullcontext(Generator()),
                                            lambda: nullcontext(reviewer)) as cycle:
                    cycle.construct(envelope)
                    offered = ((0, {'text': 'A submitted thought.'}),)
                    if corrected['accepted']:
                        self.assertEqual(cycle.verify(envelope, offered), [])
                    else:
                        with self.assertRaisesRegex(ModelError, 'each offered slot exactly once'):
                            cycle.verify(envelope, offered)
                self.assertEqual(len(seen), 2)
                self.assertEqual(seen[0]['snapshot_sha256'], seen[1]['snapshot_sha256'])
                self.assertIs(seen[0]['offered'], seen[1]['offered'])
                self.assertEqual(seen[1]['contract_correction']['expected_slots'], [0])
