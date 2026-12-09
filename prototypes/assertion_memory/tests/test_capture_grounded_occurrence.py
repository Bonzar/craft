"""Guard exact calendar precision and occurrence evidence through assertion reuse."""
from types import SimpleNamespace

from prototypes.assertion_memory.capture_question_research import (
    _keeps_verified_event_time,
    _keeps_verified_relationships,
)
from prototypes.assertion_memory.event_time import bind, project


def test_today_uses_producer_time_in_explicit_calendar_without_invented_clock():
    fragment = SimpleNamespace(record_index=0)
    origin = {'source_message_at': '2026-12-08T22:12:00+00:00',
              'recorded_at': '2026-12-11T15:00:00+00:00', 'timezone': 'Europe/Moscow'}
    catalog = SimpleNamespace(fragments={0: fragment}, records=[{'origin': origin}])
    proposal = {'basis_option': 0, 'anchor': 'utterance-day', 'local_date': None,
                'local_time': None, 'timezone': None, 'part_of_day': None}
    event = bind(proposal, [0], catalog)
    assert project({'event_time': event})['valid_at'] == '2026-12-09'
    assert project({'event_time': event})['valid_precision'] == 'day'
    assert event['time'] is None
    assert not _keeps_verified_event_time(None, event)
    assert _keeps_verified_event_time(event, event)
    assert not _keeps_verified_event_time({'date': '2026-12-08'}, event)

    # Transport offset alone must not be mistaken for the speaker's calendar.
    origin['timezone'] = None
    assert bind(proposal, [0], catalog) is None


def test_reuse_keeps_only_exact_occurrence_pin_and_does_not_require_raw_repeats():
    occurrence_pin = {'thought_id': 'attempt-a', 'version': 2}
    text_only = SimpleNamespace(bases=[{'event_id': 'current-observation'}])
    wrong_version = SimpleNamespace(bases=[{'thought_id': 'attempt-a', 'version': 1}])
    wrong_attempt = SimpleNamespace(bases=[{'thought_id': 'attempt-b', 'version': 2}])
    exact = SimpleNamespace(bases=[occurrence_pin])
    proposal = [occurrence_pin, {'event_id': 'current-observation'}]
    assert not _keeps_verified_relationships(text_only, proposal)
    assert not _keeps_verified_relationships(wrong_version, proposal)
    assert not _keeps_verified_relationships(wrong_attempt, proposal)
    assert _keeps_verified_relationships(exact, proposal)
