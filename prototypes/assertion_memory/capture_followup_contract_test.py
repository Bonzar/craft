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
