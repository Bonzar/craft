"""Deterministic contracts for binding event dates to the correct clock."""
import unittest
from types import SimpleNamespace

from prototypes.assertion_memory.event_time import bind, different_days, project


class EventTimeTests(unittest.TestCase):
    def source(self, at, zone='Europe/Moscow'):
        return SimpleNamespace(fragments=[SimpleNamespace(record_index=0)],
                               records=[{'origin': {'source_message_at':at, 'timezone':zone,
                                                    'recorded_at':'2026-12-05T11:00:00Z'}}])

    def proposal(self, **overrides):
        return dict({'basis_option':0, 'anchor':'utterance-day', 'local_date':None,
                     'local_time':None, 'part_of_day':'утром', 'timezone':None}, **overrides)

    def test_speaker_day_can_differ_from_both_utc_and_ingestion_day(self):
        resolved = bind(self.proposal(), [0], self.source('2026-12-01T21:02:00Z'))
        self.assertEqual(resolved['date'], '2026-12-02')
        self.assertEqual(project({'event_time':resolved})['valid_at'], '2026-12-02')
        self.assertIsNone(resolved['time'])

    def test_missing_origin_or_timezone_is_not_replaced_by_ingestion(self):
        self.assertIsNone(bind(self.proposal(),[0],self.source(None)))
        self.assertIsNone(bind(self.proposal(),[0],self.source('2026-12-01T21:02:00Z',None)))

    def test_explicit_other_day_and_time_win(self):
        value = bind(self.proposal(anchor='stated',local_date='2026-11-24',local_time='19:00',
                                   part_of_day=None), [0], self.source('2026-12-02T03:00:00Z'))
        self.assertEqual(project({'event_time':value})['valid_at'], '2026-11-24T19:00:00+03:00')

    def test_reject_unselected_evidence(self):
        with self.assertRaises(ValueError):
            bind(self.proposal(),[],self.source('2026-12-02T03:00:00Z'))

    def test_habit_without_event_and_different_mornings(self):
        self.assertIsNone(bind(None, [0], self.source('2026-12-01T03:00:00Z')))
        left = bind(self.proposal(), [0], self.source('2026-12-01T03:00:00Z'))
        right = bind(self.proposal(), [0], self.source('2026-12-02T03:00:00Z'))
        self.assertTrue(different_days(left,right))
        self.assertFalse(different_days(left,None))

if __name__ == '__main__':
    unittest.main()
