import json
import sqlite3
import unittest
from pathlib import Path
from capture_storage_acceptance import CASE, capture_snapshot, rubric


class BookingSnapshot(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE memory_raw_events(id, prompt);
            CREATE TABLE memory_thoughts(id, current_version);
            CREATE TABLE memory_thought_versions(thought_id, version, payload);
            INSERT INTO memory_raw_events VALUES ('assistant', 'Я не бронировал.');
            INSERT INTO memory_thoughts VALUES ('visit', 2);
        """)
        self.db.executemany("INSERT INTO memory_thought_versions VALUES (?, ?, ?)", [
            ("retired", 1, json.dumps({"text":"Ассистент не бронировал."})),
            ("visit", 1, json.dumps({"text":"Визит запланирован."})),
            ("visit", 2, json.dumps({"text":"Визит отменён."})),
        ])

    def test_preserves_archived_and_retired_in_pre_question_evidence(self):
        snap = capture_snapshot(self.db, 2, {"assistant":{"text":"Я не бронировал.","role":"assistant"}})
        self.assertEqual(snap["raw"][0]["role"], "assistant")
        self.assertFalse(snap["bad_raw_ids"])
        self.assertEqual([(r["id"], r["version"], r["is_head"]) for r in snap["thought_versions"]],
                         [("retired", 1, False), ("visit", 1, False), ("visit", 2, True)])

    def test_shared_criterion_and_case_specific_controls_cover_every_fixture(self):
        fixtures = Path(__file__).with_name("autocapture-dialogues.json")
        self.assertEqual(set(CASE), set(json.loads(fixtures.read_text())))
        for case in CASE:
            self.assertEqual([x["id"] for x in rubric(case)],
                             ["grounded-independent-thoughts", "case-specific-capture"])
        self.assertIn("raw assistant statement must remain", CASE["cancel-plan"])
        self.assertIn("genuinely informative visible agent", CASE["code-development"])

    def test_loss_or_mutation_of_raw_is_not_pass(self):
        snap = capture_snapshot(self.db, 1, {"assistant":{"text":"Перефразировано.","role":"assistant"},
                                             "missing":{"text":"x","role":"user"}})
        self.assertEqual(snap["bad_raw_ids"], ["assistant", "missing"])
