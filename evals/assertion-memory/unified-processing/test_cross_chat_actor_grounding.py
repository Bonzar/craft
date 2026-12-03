import unittest
from cross_chat_search_acceptance import actor_grounding_issues, actor_reference_ids


class ActorGroundingTest(unittest.TestCase):
    def test_user_cancel_alone_does_not_support_no_assistant_booking(self):
        self.assertEqual(actor_grounding_issues({'raw_basis_ids': ['user-cancel']}, {'assistant-msg'}),
                         ['assistant_action_answer_missing_assistant_source'])

    def test_one_exact_assistant_receipt_is_enough(self):
        self.assertEqual(actor_grounding_issues({'raw_basis_ids': ['user-cancel', 'assistant-msg-2']},
                                              {'assistant-msg-1', 'assistant-msg-2'}), [])

    def test_missing_positive_control_is_not_a_pass(self):
        self.assertEqual(actor_grounding_issues({'raw_basis_ids': ['unrelated']}, set()),
                         ['assistant_action_control_missing_ground_fixture'])

    def test_manifest_is_filtered_and_bound_to_admitted_id(self):
        items = [{'role': 'user', 'text': 'Отмена.'},
                 {'role': 'tool', 'visibility': 'internal', 'text': 'private'},
                 {'role': 'assistant', 'text': 'Бронь не оформлял.',
                  'eval_ground': 'assistant-booking-action'}]
        self.assertEqual(actor_reference_ids({'items': items}, [items[0], items[2]], ['u', 'a']), {'a'})
        with self.assertRaises(ValueError):
            actor_reference_ids({'items': items}, [items[0], items[0]], ['u', 'wrong'])
