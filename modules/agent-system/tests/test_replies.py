"""Replay the boundaries between receipt, a Craft update and showing the reply."""

import itertools
import json
from pathlib import Path
import subprocess
import sys
import unittest

LIB = Path(__file__).resolve().parents[1] / "lib"
sys.path.insert(0, str(LIB))
from replies import plan


def request(key, block, version=1, replaces=None):
    return dict(key=key, block=block, version=version, replaces=replaces)


def row(block, *answers, version=1):
    return dict(block=block, version=version, answers=[
        dict(answer=a, version=version) for a in answers])


def display(key, answer, state="shown"):
    return dict(key=key, answer=answer, state=state)


def snapshot(*requests, rows=(), history=()):
    return dict(complete=True, requests=list(requests), rows=list(rows), history=list(history))


A = request(1, 11)
B = request(2, 12)  # Same words, independent question.
EDIT = request(3, 13, 2, 1)


class Replies(unittest.TestCase):
    def test_orders_of_recovery_do_not_change_the_chosen_question(self):
        # Re-reading the original, the pending correction and the final write
        # in any order must give the same result. A second chat is independent.
        requests = [A, B, request(3, None, 2, 1), EDIT]
        rows = [row(11, 101), row(12, 102), row(13, 103, version=2)]
        for inputs in itertools.permutations(requests):
            for blocks in itertools.permutations(rows):
                data = snapshot(*inputs, rows=blocks, history=[display(1, 101)])
                self.assertEqual(plan(data), [
                    {"key": 2, "action": "reply", "answer": 102},
                    {"key": 3, "action": "replace", "answer": 103, "previous": 101}])

    def test_without_a_display_history_only_match_references(self):
        data = snapshot(A, B, EDIT, rows=[row(11, 101), row(12), row(13, 103, version=2)])
        data["history"] = None
        self.assertEqual(plan(data), [
            {"key": 2, "action": "wait"}, {"key": 3, "action": "matched", "answer": 103}])
        data["rows"][2] = row(13, 103, 104, version=2)
        self.assertEqual(plan(data)[1], {"key": 3, "action": "review"})

    def test_answers_can_arrive_in_reverse_order_even_for_identical_text(self):
        data = snapshot(A, B, rows=[row(12, 102), row(11)])
        self.assertEqual(plan(data), [
            {"key": 1, "action": "wait"}, {"key": 2, "action": "reply", "answer": 102}])
        data["history"] = [display(2, 102)]
        data["rows"][1] = row(11, 101)
        self.assertEqual(plan(data), [
            {"key": 1, "action": "reply", "answer": 101}, {"key": 2, "action": "done"}])

    def test_correction_is_effective_before_the_write_and_survives_reread(self):
        pending = request(3, None, 2, 1)
        data = snapshot(A, B, pending, rows=[row(11, 101), row(12, 102)])
        self.assertEqual(plan(data), [
            {"key": 2, "action": "reply", "answer": 102}, {"key": 3, "action": "wait"}])
        data["requests"] += [EDIT, EDIT, pending, A]
        data["rows"] += [row(13, 103, version=2)]
        expected = [{"key": 2, "action": "reply", "answer": 102},
                    {"key": 3, "action": "reply", "answer": 103}]
        self.assertEqual(plan(data), expected)
        data["requests"].reverse()
        self.assertEqual(plan(json.loads(json.dumps(data))), expected)

    def test_withdraw_early_or_replace_in_one_message(self):
        data = snapshot(A, EDIT, rows=[row(11, 101), row(13, version=2)],
                        history=[display(1, 101)])
        self.assertEqual(plan(data), [{"key": 3, "action": "withdraw", "previous": 101}])
        data["rows"][1] = row(13, 103, version=2)
        self.assertEqual(plan(data), [
            {"key": 3, "action": "replace", "previous": 101, "answer": 103}])
        data["history"] = [display(1, 101, "withdrawn")]
        self.assertEqual(plan(data), [{"key": 3, "action": "reply", "answer": 103}])
        data["history"].append(display(3, 103))
        self.assertEqual(plan(data), [{"key": 3, "action": "done"}])

    def test_late_copy_cannot_undo_a_second_correction(self):
        latest = request(4, 14, 3, 3)
        data = snapshot(latest, EDIT, A, EDIT,
                        rows=[row(13, 103, version=2), row(14, 104, version=3), row(11, 101)],
                        history=[display(1, 101)])
        self.assertEqual(plan(data), [
            {"key": 4, "action": "replace", "answer": 104, "previous": 101}])

    def test_even_an_unchanged_conclusion_requires_a_fresh_decision(self):
        edit = request(3, 13, 1, 1)
        data = snapshot(A, edit, rows=[row(11, 101), row(13)])
        self.assertEqual(plan(data), [{"key": 3, "action": "wait"}])
        data["rows"][1] = row(13, 103)
        self.assertEqual(plan(data), [{"key": 3, "action": "reply", "answer": 103}])

    def test_unknown_write_cannot_reopen_the_previous_version(self):
        data = snapshot(A, request(3, None, 2, 1), rows=[row(11, 101)],
                        history=[display(1, 101)])
        self.assertEqual(plan(data), [{"key": 3, "action": "withdraw", "previous": 101}])
        # A row appeared but the caller has not established whose write succeeded.
        data["rows"].append(row(13, 103, version=2))
        with self.assertRaises(ValueError):
            plan(data)

    def test_multiple_claims_to_the_same_visible_reply_are_a_conflict(self):
        data = snapshot(A, B, rows=[row(11), row(12)],
                        history=[display(1, 101), display(2, 101)])
        with self.assertRaises(ValueError):
            plan(data)

    def test_ambiguous_reply_holds_only_its_branch(self):
        data = snapshot(A, B, rows=[row(11, 101, 102), row(12, 103)])
        self.assertEqual(plan(data), [
            {"key": 1, "action": "review"}, {"key": 2, "action": "reply", "answer": 103}])

    def test_long_history_does_not_use_the_recursion_limit(self):
        chain = [request(k, k, replaces=k-1 or None) for k in range(1, 2001)]
        data = snapshot(*reversed(chain), rows=[row(k, k) for k in range(1, 2001)])
        self.assertEqual(plan(data), [{"key": 2000, "action": "reply", "answer": 2000}])

    def test_uncertain_display_blocks_just_that_question(self):
        data = snapshot(A, B, EDIT, rows=[row(11, 101), row(12, 102), row(13, 103, version=2)],
                        history=[display(1, 101, "unknown")])
        self.assertEqual(plan(data), [
            {"key": 2, "action": "reply", "answer": 102}, {"key": 3, "action": "review"}])

    def test_check_again_instead_of_guessing_at_a_reply(self):
        stale = row(11, 101)
        stale["answers"][0]["version"] = 2
        cases = [snapshot(A), snapshot(A, rows=[row(11, 101, 102)]),
                 snapshot(A, rows=[stale]), snapshot(A, rows=[row(11, 101, version=7)]),
                 snapshot(A, rows=[row(11, 101)], history=[display(1, 102)])]
        for data in cases:
            with self.subTest(snapshot=data):
                self.assertEqual(plan(data), [{"key": 1, "action": "review"}])

    def test_no_plan_from_incomplete_or_conflicting_evidence(self):
        cases = [dict(snapshot(A), complete=False), dict(snapshot(A), complete=1),
                 snapshot(A, request(1, 13)), snapshot(A, request(1, 11, 2)),
                 snapshot(A, request(2, 11)), snapshot(EDIT),
                 snapshot(A, EDIT, request(4, 14, 3, 1)),
                 snapshot(request(1, 11, 1, 2), request(2, 12, 1, 1)),
                 snapshot(A, B, rows=[row(11, 101), row(12, 101)]),
                 snapshot(A, rows=[row(11, 101), row(11, 102)]),
                 snapshot(A, history=[display(2, 101)]),
                 snapshot(A, history=[display(1, 101), display(1, 101, "unknown")]),
                 snapshot(request(True, 11)), snapshot(A, rows=[row(11, False)])]
        for data in cases:
            with self.subTest(snapshot=data), self.assertRaises(ValueError):
                plan(data)

    def test_cli_never_echoes_input_or_returns_a_partial_plan(self):
        for bad in (b"private-example", b'{"complete":false,"raw":"private-example"}',
                    b'{"complete":true,"requests":[],"rows":[],"history":[],"complete":true}'):
            result = subprocess.run([sys.executable, "-IB", str(LIB / "replies.py")],
                                    input=bad, capture_output=True, check=False)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stdout), {"action": "review"})
            self.assertEqual(result.stderr, b"")

    def test_documented_example_runs_without_history(self):
        example = (LIB.parent / "README.md").read_text(encoding="utf-8")
        data = example.split("## Какой ответ", 1)[1].split("```json", 1)[1].split("```", 1)[0]
        result = subprocess.run([sys.executable, "-IB", str(LIB / "replies.py")],
                                text=True, input=data, capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), [{"key": 2, "action": "wait"}])
        self.assertEqual(result.stderr, "")
