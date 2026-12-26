"""Regression tests with a private database and a controllable clock per test."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cycle import Cycle


class CycleTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = str(Path(directory.name) / "test.sqlite")
        self.t = 1000
        self.c = self.connect()
        self.assertIs(self.c.open("demo"), True)

    def connect(self):
        client = Cycle(self.path, now=lambda: self.t)
        if callable(getattr(client, "close", None)):
            self.addCleanup(client.close)
        return client

    def test_duplicate_after_restart_does_not_reset_lease_or_completion(self):
        attempt = self.c.claim("demo")
        other = self.connect()
        self.assertIs(other.open("demo"), False)
        with self.assertRaises(ValueError):
            other.claim("demo")
        self.c.finish("demo", attempt, "ok")
        other.review("demo", "reviewer")
        self.assertIs(self.c.open("demo"), False)
        self.assertEqual(self.c.state("demo"), "done")
        with self.assertRaises(ValueError):
            self.c.claim("demo")

    def test_crash_recovery_fences_previous_worker(self):
        first = self.c.claim("demo")
        self.t += 59
        other = self.connect()
        with self.assertRaises(ValueError):
            other.claim("demo")
        self.t += 2
        second = other.claim("demo")
        self.assertNotEqual(first, second)
        with self.assertRaises(ValueError):
            self.c.finish("demo", first, "ok")
        other.finish("demo", second, "ok")
        self.assertEqual(self.c.state("demo"), "review")

    def test_expired_worker_cannot_finish_even_before_reassignment(self):
        attempt = self.c.claim("demo")
        self.t += 61
        with self.assertRaises(ValueError):
            self.c.finish("demo", attempt, "ok")

    def test_retry_budget_survives_restarts(self):
        for expected in ("ready", "ready", "failed"):
            client = self.connect()
            attempt = client.claim("demo")
            client.finish("demo", attempt, "error")
            self.assertEqual(client.state("demo"), expected)
        with self.assertRaises(ValueError):
            self.c.claim("demo")

    def test_repeated_timeouts_cannot_loop_forever(self):
        for _ in range(3):
            self.c.claim("demo")
            self.t += 61
        with self.assertRaises(ValueError):
            self.c.claim("demo")
        self.assertEqual(self.c.state("demo"), "failed")

    def test_worker_cannot_approve_or_skip_review(self):
        attempt = self.c.claim("demo")
        with self.assertRaises(ValueError):
            self.c.review("demo", "reviewer")
        self.c.finish("demo", attempt, "ok")
        with self.assertRaises(ValueError):
            self.c.review("demo", "worker")
        self.assertEqual(self.c.state("demo"), "review")
        with self.assertRaises(ValueError):
            self.c.claim("demo")
        self.c.review("demo", "reviewer")
        self.assertEqual(self.c.state("demo"), "done")

    def test_external_step_is_not_replayed_after_timeout(self):
        attempt = self.c.claim("demo")
        self.c.finish("demo", attempt, "external")
        self.t += 600
        other = self.connect()
        with self.assertRaises(ValueError):
            other.claim("demo")
        with self.assertRaises(ValueError):
            other.review("demo", "reviewer")
        self.assertEqual(other.state("demo"), "waiting")

    def test_cancel_fences_inflight_work(self):
        attempt = self.c.claim("demo")
        self.c.cancel("demo")
        with self.assertRaises(ValueError):
            self.c.finish("demo", attempt, "ok")
        self.t += 61
        with self.assertRaises(ValueError):
            self.c.claim("demo")
        self.assertIs(self.c.open("demo"), False)

    def test_unknown_action_is_rejected(self):
        attempt = self.c.claim("demo")
        with self.assertRaises(ValueError):
            self.c.finish("demo", attempt, "change_permissions")
        self.c.finish("demo", attempt, "ok")
        self.assertEqual(self.c.state("demo"), "review")


if __name__ == "__main__":
    unittest.main()
