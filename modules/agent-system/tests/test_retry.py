"""Retry the message to an existing worker, never assign the work twice."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from test_delivery import CFG, KEY, REV, NEW_REV, action, delivery, uid


class RetryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.sent = []
        self.note = "Как изменится выбор после сверки?"

    def call(self, op="status", key=KEY, at=1000, error=None, **kw):
        def post(target, body):
            self.sent.append((target, body))
            if error:
                raise error
        return action(CFG, self.state, op, key, at, interactive=True, execute=post,
                      read_note=lambda: self.note, **kw)

    def test_same_request_survives_repeated_interruptions_until_success(self):
        self.assertEqual(self.call(outcome=True), "ready")
        for i in range(18):
            error = (delivery.SubmissionUncertain if i % 2
                     else delivery.StartedWithoutResult)
            with self.assertRaises(error):
                self.call("write", at=1000 + i, error=error("private error"))
            self.assertEqual(self.call(), "ready")
            self.assertEqual(self.call(outcome=True), "uncertain" if i % 2 else "started")
        self.assertEqual(self.call("write", at=1100), "deliver")
        self.assertEqual(self.call(outcome=True), "success")
        self.assertEqual(self.call(), "recorded")
        self.assertEqual(self.call("send"), "recorded")
        self.assertEqual(len(self.sent), 19)
        self.assertEqual(len(set(self.sent)), 1)
        for f in self.state.iterdir():
            self.assertNotIn(self.note.encode(), f.read_bytes())
            self.assertNotIn(b"private error", f.read_bytes())

    def test_legacy_attempt_is_not_success_or_a_new_key(self):
        self.call()
        with sqlite3.connect(self.state / "handover.sqlite") as db:
            db.execute("INSERT INTO handover VALUES(?,?,?,?,NULL,0)", (*KEY, 700))
        self.assertEqual(self.call(outcome=True), "unknown")
        self.assertEqual(self.call(elapsed=True), "recorded 300")
        self.assertEqual(self.call("send"), "deliver")
        self.assertEqual(self.call(outcome=True), "success")
        with sqlite3.connect(self.state / "handover.sqlite") as db:
            self.assertEqual(db.execute("SELECT * FROM handover").fetchall(),
                             [(*KEY, 700, None, 0)])

    def test_busy_on_retry_does_not_erase_the_first_attempt(self):
        worker, card, _ = KEY
        key = worker, card, card
        route = dict(owner=uid(8), revision=REV)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("write", key, error=delivery.SubmissionUncertain(), **route)
        self.assertEqual(self.call("send", key, 1510,
                                   error=delivery.NotSubmitted("busy"), **route), "busy")
        self.assertEqual(self.call(key=key, at=1600, elapsed=True), "recorded 600")
        self.assertEqual(self.call(key=key), "ready")
        self.assertEqual(self.call("send", key, 1610, **route), "deliver")
        self.assertEqual(self.call("send", key, 1611, **route), "recorded")

    def test_retry_rechecks_version_and_review_assignment(self):
        route = dict(owner=uid(8), review=True, revision=REV)
        def send(key=KEY, **route):
            state, token = self.call(key=key, **route).split()
            self.assertEqual(state, "ready")
            return token
        first = send(**route)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", snapshot=first, error=delivery.SubmissionUncertain(), **route)
        second = send(**route)
        self.assertNotEqual(first, second)
        self.assertEqual(self.call("send", snapshot=first, **route), "unavailable")
        self.assertEqual(self.call("write", snapshot=second, **route), "deliver")
        self.assertEqual(self.call(outcome=True), "success")
        self.assertEqual(self.call("send", (uid(8), *KEY[1:]), 2000,
                                   review=True, pending_for=KEY[0], revision=REV), "unavailable")
        self.assertEqual(len(self.sent), 2)

    def test_reassignment_between_attempts_stops_the_old_review(self):
        route = dict(owner=uid(8), review=True, revision=REV)
        token = self.call(**route).split()[1]
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", snapshot=token, error=delivery.SubmissionUncertain(), **route)
        retry = self.call(**route).split()[1]
        next_key = (uid(6), *KEY[1:])
        replacement = {**route, "revision": NEW_REV}
        token = self.call(key=next_key, **replacement).split()[1]
        self.assertEqual(self.call("send", next_key, snapshot=token, **replacement), "deliver")
        self.assertEqual(self.call("send", snapshot=retry, **route), "unavailable")
        self.assertEqual(len(self.sent), 2)

    def test_question_and_reply_can_retry_without_changing_destinations(self):
        for kw, key in [({"question": True}, KEY), ({}, (uid(6), *KEY[1:]))]:
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("send", key, error=delivery.SubmissionUncertain(), **kw)
            self.assertEqual(self.call("send", key, **kw), "deliver")
            self.assertEqual(self.call("send", key, **kw), "recorded")
            self.assertEqual(self.sent[-1], self.sent[-2])

    def test_outcome_only_reads_the_specified_attempt(self):
        self.call("write")
        self.assertEqual(self.call(key=(uid(6), *KEY[1:]), outcome=True), "ready")
        self.assertEqual(self.call(key=(*KEY[:2], uid(71)), outcome=True), "ready")
        for op in ("send", "write"):
            with self.assertRaises(ValueError):
                self.call(op, outcome=True)
        with self.assertRaises(ValueError):
            self.call(elapsed=True, outcome=True)
        with self.assertRaises(ValueError):
            self.call(key=(uid(55), *KEY[1:]), outcome=True)
        self.assertEqual(len(self.sent), 1)

    def test_colleague_can_explicitly_repeat_even_after_a_success(self):
        self.assertEqual(self.call("write"), "deliver")
        self.assertEqual(self.call("send"), "recorded")
        self.assertEqual(self.call(repeat=True), "ready")
        self.assertEqual(self.call("write", repeat=True), "deliver")
        self.assertEqual(self.sent, [self.sent[0]] * 2)
        self.assertEqual(self.call(), "recorded")
        (self.state / "paused").touch()
        self.assertEqual(self.call("send", repeat=True), "paused")
        self.assertEqual(len(self.sent), 2)

    def test_explicit_repeat_cannot_reuse_review_snapshot_or_change_destination(self):
        route = dict(owner=uid(8), review=True, revision=REV)
        token = self.call(**route).split()[1]
        self.assertEqual(self.call("send", snapshot=token, **route), "deliver")
        seen = self.call(**route).split()[1]
        self.assertEqual(self.call("send", snapshot=seen, repeat=True, **route), "unavailable")
        state, token = self.call(repeat=True, **route).split()
        self.assertEqual(state, "ready")
        self.assertEqual(self.call("send", snapshot=token, repeat=True, **route), "deliver")
        self.assertEqual(self.call("send", snapshot=token, repeat=True, **route), "unavailable")
        self.assertEqual(len(self.sent), 2)
