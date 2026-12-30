"""Crash and restart the local reader. Nothing here can post to a chat."""

import copy
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from test_replies import A, B, EDIT, LIB, display, request, row, snapshot


READER = LIB / "replies.py"
# Model only the upstream store. It owns the facts. The reader never opens it.
INTERRUPT = """
import json, os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA synchronous=FULL")
db.execute("CREATE TABLE view(data TEXT)")
db.execute("INSERT INTO view VALUES (?)", (json.dumps(json.load(sys.stdin)),))
db.commit()
os._exit(73)
"""


class Recovery(unittest.TestCase):
    def read(self, before, current, *, valid=True):
        data = dict(before=before, current=current)
        result = subprocess.run([sys.executable, "-IB", str(READER), "--recover"],
                                input=json.dumps(data), text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0 if valid else 2)
        self.assertEqual(result.stderr, "")
        out = json.loads(result.stdout)
        if not valid:
            self.assertEqual(out, {"action": "review"})
            return
        self.assertTrue(all(r["action"] in ("wait", "review", "done", "matched") for r in out))
        return out

    def interrupt(self, before):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events"
            worker = subprocess.run([sys.executable, "-IB", "-c", INTERRUPT, str(path)],
                                    input=json.dumps(before), text=True, capture_output=True, timeout=5)
            self.assertEqual(worker.returncode, 73)
            db = sqlite3.connect(path)
            try:
                return json.loads(db.execute("SELECT data FROM view").fetchone()[0])
            finally:
                db.close()

    def setUp(self):
        self.first = snapshot(A, B, rows=[row(11, 101), row(12, 102)])
        self.latest = snapshot(A, B, EDIT, rows=[*self.first["rows"], row(13, 103, version=2)])
        self.other = {"key": 2, "action": "matched", "answer": 102}

    def test_interrupt_before_the_correction_has_a_craft_block(self):
        pending = copy.deepcopy(self.first)
        pending["requests"].append(request(3, None, 2, 1))
        before = self.interrupt(pending)
        self.assertEqual(self.read(before, self.first), [self.other, {"key": 3, "action": "wait"}])
        self.assertEqual(self.read(before, self.latest),
                         [self.other, {"key": 3, "action": "matched", "answer": 103}])

    def test_interrupt_between_display_and_confirmation(self):
        pending = dict(self.latest, history=[display(3, 103, "unknown")])
        before = self.interrupt(pending)
        for history in ([], None, [display(3, 103, "unknown")]):
            self.assertEqual(self.read(before, dict(self.latest, history=history)),
                             [self.other, {"key": 3, "action": "review"}])
        # Only an independent confirmation of the same version resolves it.
        visible = dict(self.latest, history=[display(3, 103)])
        self.assertEqual(self.read(before, visible), [self.other, {"key": 3, "action": "done"}])

    def test_a_lost_binding_or_confirmation_cannot_reopen_an_earlier_answer(self):
        prior = dict(self.latest, history=[display(3, 103)])
        for data in (self.first, self.latest, dict(self.latest, history=None)):
            self.assertEqual(self.read(prior, data), [self.other, {"key": 3, "action": "review"}])

    def test_changed_text_at_one_link_and_a_stale_answer_after_a_correction(self):
        prior = dict(self.first, history=[display(1, 101)])
        changed = dict(self.first, rows=[row(11, 104), row(12, 102)], history=[display(1, 104)])
        self.assertEqual(self.read(prior, changed), [{"key": 1, "action": "review"}, self.other])
        for rows in (self.latest["rows"], [row(11, 101), row(12, 102)]):
            now = dict(self.latest, rows=rows, history=prior["history"])
            self.assertEqual(self.read(prior, now), [self.other, {"key": 3, "action": "review"}])

    def test_unknown_or_empty_history_is_never_a_send_instruction(self):
        for evidence in (None, []):
            before = dict(self.first, history=evidence)
            self.assertEqual(self.read(before, self.first),
                             [{"key": 1, "action": "matched", "answer": 101}, self.other])

    def test_a_relabelled_reply_cannot_confirm_a_new_question_version(self):
        # Question 3 corrects 1. The same signed reply was based on version 1.
        before = copy.deepcopy(self.latest)
        before["rows"][2]["answers"][0]["version"] = 1
        for history in (None, [], [display(3, 103)]):
            with self.subTest(history=history):
                current = dict(self.latest, history=history)
                self.assertEqual(self.read(before, current),
                                 [self.other, {"key": 3, "action": "review"}])
        # A newly signed answer can resolve it. Question 2 stayed independent.
        new = dict(self.latest, rows=[row(13, 104, version=2), *self.first["rows"]])
        self.assertEqual(self.read(before, new),
                         [self.other, {"key": 3, "action": "matched", "answer": 104}])

    def test_dispute_about_a_superseded_answer_leaves_the_new_reply_usable(self):
        before = copy.deepcopy(self.first)
        before["rows"][0]["answers"][0]["version"] = 9
        self.assertEqual(self.read(before, self.latest),
                         [self.other, {"key": 3, "action": "matched", "answer": 103}])

    def test_a_second_unwritten_correction_can_arrive_before_the_first_is_saved(self):
        before = snapshot(B, A, request(4, None, 3, 3), request(3, None, 2, 1))
        current = dict(self.latest, requests=[EDIT, B, A])
        self.assertEqual(self.read(before, current), [self.other, {"key": 4, "action": "wait"}])
        current["requests"].insert(0, request(4, 14, 3, 3))
        current["rows"] = [row(14, 104, version=3)] + current["rows"]
        self.assertEqual(self.read(before, current),
                         [self.other, {"key": 4, "action": "matched", "answer": 104}])

    def test_a_regressed_or_withdrawn_attempt_does_not_become_a_fresh_match(self):
        for state in ("withdrawn", "unknown", "shown"):
            before = dict(self.first, history=[display(1, 101, state)])
            self.assertEqual(self.read(before, self.latest),
                             [self.other, {"key": 3, "action": "review"}])
        pending = snapshot(A, B, request(3, None, 2, 1), rows=self.first["rows"])
        self.assertEqual(self.read(self.latest, pending), [self.other, {"key": 3, "action": "review"}])

    def test_a_misspelled_flag_cannot_silently_switch_to_normal_mode(self):
        result = subprocess.run([sys.executable, "-IB", str(READER), "--recove"],
                                input=json.dumps(self.first), text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {"action": "review"})
        self.assertEqual(result.stderr, "")

    def test_conflicting_keys_or_incomplete_input_stop_the_read(self):
        self.read(dict(self.first, complete=False), self.latest, valid=False)
        self.read(self.first, dict(self.latest, complete=False), valid=False)
        self.read(self.first, snapshot(request(1, 18)), valid=False)
        self.read(self.first, snapshot(B, rows=[row(12, 101)]), valid=False)
        self.read(snapshot(A, history=[display(1, 104)]),
                  snapshot(B, rows=[row(12, 104)]), valid=False)
        self.read(self.latest, snapshot(A, request(4, 14, 2, 1)), valid=False)
        self.read(self.first, dict(self.first, raw="private-example"), valid=False)
