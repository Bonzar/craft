"""Exercise both callback formats locally without invoking the CLI or transports."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from hosted import Manager, validate
from manager import callback, revision, source

ACTORS = {"worker": "fixture-worker", "reviewer": "fixture-reviewer"}


class CallbackTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.t = 1000
        self.revision = revision()
        self.team = self.new_team("one")

    def new_team(self, name):
        team = Manager(self.root / (name + ".sqlite"), now=lambda: self.t)
        self.addCleanup(team.close)
        team.start(self.revision)
        return team

    def hosted_ticket(self, team, turn="turn-1"):
        observer = dict(threadId="worker-1", turnId=turn,
                        method="turn/completed", status="completed")
        ticket = team.reserve(observer["threadId"])
        team.bind(ticket["nonce"], turn)
        reply = dict(nonce=ticket["nonce"], revision=self.revision, result="ok")
        return observer, reply

    def test_source_exact_fields_and_revision(self):
        record = source()
        self.assertRegex(self.revision, r"^[0-9a-f]{64}$")
        self.assertEqual(validate(record), self.revision)
        for extra in ({"text": "synthetic"}, {"identity": "worker-1"}, {"scope": None}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                validate({**record, **extra})

    def test_hosted_requires_trusted_completion(self):
        observer, reply = self.hosted_ticket(self.team)
        for change in ({"status": "failed"}, {"method": "turn/started"},
                       {"threadId": "worker-2"}, {"turnId": "turn-2"},
                       {"sender": "worker-1"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                callback(self.team, "hosted", {**observer, **change}, reply)
        for change in ({"threadId": "worker-1"}, {"status": "completed"},
                       {"revision": "0" * 64}, {"result": "skip"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                callback(self.team, "hosted", observer, {**reply, **change})
        self.assertTrue(callback(self.team, "hosted", observer, reply))
        self.assertFalse(callback(self.team, "hosted", observer, reply))
        self.assertEqual(self.team.next()["role"], "reviewer")

    def test_native_requires_final_sender_and_rejects_hosted_replay(self):
        worker = ACTORS["worker"]
        nonce = self.team.reserve(worker)["nonce"]
        self.team.bind(nonce, "native:" + nonce)
        observer = dict(sender=worker, type="FINAL_ANSWER")
        reply = dict(nonce=nonce, revision=self.revision, result="ok")
        for change in ({"type": "MESSAGE"}, {"sender": ACTORS["reviewer"]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                callback(self.team, "native", {**observer, **change}, reply)
        spoof = dict(threadId=worker, turnId="native:" + nonce,
                     method="turn/completed", status="completed")
        with self.assertRaises(ValueError):
            callback(self.team, "hosted", spoof, reply)
        self.assertTrue(callback(self.team, "native", observer, reply))
        self.assertFalse(callback(self.team, "native", observer, reply))

    def test_timeout_at_deadline_requires_reconciliation(self):
        observer, reply = self.hosted_ticket(self.team)
        self.t += 600
        with self.assertRaises(ValueError):
            callback(self.team, "hosted", observer, reply)
        self.assertEqual(self.team.next()["action"], "reconcile")
        with self.assertRaises(ValueError):
            self.team.reserve("worker-2")
        self.team.expire(reply["nonce"])
        self.assertEqual(self.team.next()["action"], "dispatch")

    def test_only_three_distinct_attempts(self):
        for attempt in range(1, 4):
            self.assertEqual(self.team.next()["action"], "dispatch")
            observer, reply = self.hosted_ticket(self.team, f"turn-{attempt}")
            reply["result"] = "error"
            self.assertTrue(callback(self.team, "hosted", observer, reply))
            self.assertFalse(callback(self.team, "hosted", observer, reply))
        self.assertEqual(self.team.next()["action"], "failed")
        with self.assertRaises(ValueError):
            self.team.reserve("worker-2")

    def test_parallel_teams_with_matching_observer_ids(self):
        other = self.new_team("two")
        observer, first = self.hosted_ticket(self.team)
        same_observer, second = self.hosted_ticket(other)
        self.assertEqual(observer, same_observer)
        self.assertNotEqual(first["nonce"], second["nonce"])
        with self.assertRaises(ValueError):
            callback(other, "hosted", observer, first)
        self.assertTrue(callback(self.team, "hosted", observer, first))
        self.assertEqual(other.next()["action"], "wait")
        self.team.stop()
        self.assertTrue(callback(other, "hosted", same_observer, second))
        self.assertEqual(other.next()["role"], "reviewer")
        self.assertEqual(self.team.next()["action"], "stopped")


if __name__ == "__main__":
    unittest.main()
