"""App Server repair uses a single wire draft for each rejected slot."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ..frozen_craft_runner import CONSTRUCT_SCHEMA, NativeSession, Session
from ..model import ModelError


class NativeRepairOutputTest(unittest.TestCase):
    draft = {'text': 'A delivery is due.', 'question': None, 'support_fragments': [0]}

    def exchange(self, response):
        seen = []
        def fake_turn(session, request, schema, **kwargs):
            seen.append(schema)
            return json.dumps(response)
        wire = SimpleNamespace(process=object(), _notification=lambda _: None)
        stats = {'operations': [], 'turn_ids': {'t': []}, 'tool_results': []}
        session = NativeSession(wire, 't', stats, 'generator')
        with patch.object(Session, 'turn', fake_turn):
            reply = session.turn({'operation': 'repair', 'objections': [{'slot': 0}, {'slot': 3}]},
                                 tools=(), dispatch=lambda _: self.fail('unexpected tool'))
        return reply, seen[0]

    def test_single_draft_for_each_rejected_slot_is_normalized(self):
        actual, schema = self.exchange({'0': self.draft, '3': self.draft})
        self.assertEqual(schema['required'], ['0', '3'])
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(schema['properties']['0']['type'], 'object')
        self.assertEqual(schema['properties']['3']['type'], 'object')
        wrapper = {'thoughts': [self.draft], 'needs_detail': None}
        self.assertEqual(actual, {'0': wrapper, '3': wrapper})
        self.assertEqual(CONSTRUCT_SCHEMA['properties']['thoughts']['type'], 'array')

    def test_missing_extra_or_list_valued_slots_are_rejected(self):
        for response in ({'0': self.draft}, {'0': self.draft, '3': self.draft, '7': self.draft},
                         {'0': [self.draft, self.draft], '3': self.draft}):
            with self.subTest(response=response), self.assertRaises(ModelError):
                self.exchange(response)
