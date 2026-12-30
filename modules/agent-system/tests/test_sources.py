"""Integrity of protocol evidence. No third-party imports or running services."""
import copy
import importlib.util
from pathlib import Path
import unittest


FILE = Path(__file__).resolve().parents[1] / "lab/sources.py"
spec = importlib.util.spec_from_file_location("local_sources", FILE)
sources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sources)


def received(room, eid, stamp=1700000000001):
    body = {"msgtype": "m.text", "body": "Example"}
    event = {"room_id": room, "sender": "actor", "event_id": eid, "type": "m.room.message",
             "content": body, "origin_server_ts": stamp, "other": "private test value"}
    return sources.event_record(event, room, "actor", eid, body)


class OriginTests(unittest.TestCase):
    def test_equal_times_reverse_replay_and_independent_reader_clock(self):
        first = [received("one", "a"), received("two", "b")]
        replay = [dict(r, observed_utc="2030-01-01T00:00:00Z") for r in reversed(first)]
        sources.verify_chat(first, replay)
        self.assertEqual(set(first[0]), {"room_id", "event_id", "origin_server_ts",
                                        "origin_utc", "observed_utc"})
        self.assertEqual(first[0]["origin_utc"], "2023-11-14T22:13:20.001+00:00")

    def test_never_guess_a_missing_origin(self):
        for bad in (None, -7, True, "invalid", 0):
            with self.subTest(stamp=bad), self.assertRaises(RuntimeError):
                received("one", "a", bad)

    def test_changed_room_event_or_source_clock_fails(self):
        first = [received("one", "a"), received("two", "b")]
        for field, value in (("room_id", "two"), ("event_id", "c"), ("origin_server_ts", 4)):
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                sources.verify_chat(first, [{**first[0], field: value}, first[1]])
        with self.assertRaises(RuntimeError):
            sources.verify_chat(first, [first[1]])

    def test_distinct_rooms_and_distinct_events_required_even_on_identical_reads(self):
        for other in (received("one", "b"), received("two", "a")):
            records = [received("one", "a"), other]
            with self.assertRaises(RuntimeError):
                sources.verify_chat(records, records)


class CalendarTests(unittest.TestCase):
    def setUp(self):
        self.sample = {"tasks": ["todo"],
                       "events": [{"uid": "series", "recurrence_id": f"2030-04-0{day}T10:00:00+00:00"}
                                  for day in (3, 4)]}

    def test_no_identity_or_join_in_supplied_calendar(self):
        for field in (b"UID:", b"RELATED-TO:", b"RECURRENCE-ID"):
            self.assertNotIn(field, sources.ICAL)
        sources.verify_calendar(self.sample, copy.deepcopy(self.sample))

    def test_reopened_task_and_both_occurrences_must_match(self):
        changed = copy.deepcopy(self.sample)
        changed["tasks"] = ["new"]
        with self.assertRaises(RuntimeError):
            sources.verify_calendar(self.sample, changed)
        changed = copy.deepcopy(self.sample)
        changed["events"].pop()
        with self.assertRaises(RuntimeError):
            sources.verify_calendar(self.sample, changed)

    def test_a_task_is_distinct_from_the_series(self):
        for items in ([], [""], ["series"], ["task1", "task2"]):
            x = dict(self.sample, tasks=items)
            with self.assertRaises(RuntimeError):
                sources.verify_calendar(x, x)

    def test_same_occurrence_at_different_offsets_is_ambiguous(self):
        for other in ("2030-04-03T12:00:00+02:00", "2030-04-03T10:00:00Z",
                      "2030-04-04T10:00:00", "2030-04-04", "broken"):
            value = copy.deepcopy(self.sample)
            value["events"][1]["recurrence_id"] = other
            with self.subTest(occurrence=other), self.assertRaises(RuntimeError):
                sources.verify_calendar(value, value)


if __name__ == "__main__":
    unittest.main()
