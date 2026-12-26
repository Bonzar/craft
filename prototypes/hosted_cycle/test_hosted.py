"""Hosted manager contract tests. All identities and receipts are synthetic."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from hosted import Manager


class HostedTests(unittest.TestCase):
    revision = "a" * 64

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = str(Path(directory.name) / "hosted.sqlite")
        self.t = 1000
        self.manager = Manager(self.path, now=lambda: self.t)
        self.addCleanup(lambda: self.manager.close())
        self.manager.start(self.revision)

    def restart(self):
        self.manager.close()
        self.manager = Manager(self.path, now=lambda: self.t)
        self.manager.start(self.revision)

    def dispatch(self, identity="worker-1", turn="turn-1", role="worker"):
        step = self.manager.next()
        self.assertEqual(step["action"], "dispatch")
        self.assertEqual(step["role"], role)
        ticket = self.manager.reserve(identity)
        self.assertEqual(ticket["identity"], identity)
        self.assertEqual(ticket["revision"], self.revision)
        self.assertEqual(ticket["role"], role)
        self.assertEqual(ticket["job"], step["job"])
        self.assertTrue(ticket["nonce"])
        self.manager.bind(ticket["nonce"], turn)
        return (identity, turn, ticket["nonce"], ticket["revision"], "ok")

    def test_restart_keeps_lease_and_deduplicates_receipts(self):
        receipt = self.dispatch()
        self.restart()
        self.assertEqual(self.manager.next()["action"], "wait")
        self.assertIs(self.manager.receipt(*receipt), True)
        self.restart()
        self.assertIs(self.manager.receipt(*receipt), False)
        self.assertEqual(self.manager.next()["role"], "reviewer")

    def test_invalid_receipt_does_not_consume_valid_ticket(self):
        receipt = self.dispatch()
        nonce = receipt[2]
        wrong_nonce = ("1" if nonce[0] != "1" else "2") + nonce[1:]
        for index, replacement in enumerate(
            ("worker-2", "turn-2", wrong_nonce, "b" * 64)
        ):
            with self.subTest(index=index):
                invalid = list(receipt)
                invalid[index] = replacement
                with self.assertRaises(ValueError):
                    self.manager.receipt(*invalid)
                self.assertEqual(self.manager.next()["action"], "wait")
        self.assertIs(self.manager.receipt(*receipt), True)

    def test_same_identity_cannot_review_own_work(self):
        worker = self.dispatch()
        self.assertIs(self.manager.receipt(*worker), True)
        with self.assertRaises(ValueError):
            self.manager.reserve(worker[0])
        reviewer = self.dispatch("reviewer-1", "turn-2", "reviewer")
        self.assertNotEqual(worker[2], reviewer[2])
        self.assertIs(self.manager.receipt(*reviewer), True)
        self.assertIs(self.manager.receipt(*reviewer), False)
        self.restart()
        self.assertEqual(self.manager.next()["job"], "followup")
        self.manager.receipt(*self.dispatch("worker-1", "turn-3"))
        self.manager.receipt(*self.dispatch("reviewer-1", "turn-4", "reviewer"))
        self.assertEqual(self.manager.next()["action"], "done")

    def test_stale_turn_after_reassignment(self):
        stale = self.dispatch()
        self.t += 599
        self.assertEqual(self.manager.next()["action"], "wait")
        self.t += 2
        self.assertEqual(self.manager.next()["action"], "reconcile")
        self.manager.expire(stale[2])
        current = self.dispatch("worker-2", "turn-2")
        self.assertNotEqual(stale[2], current[2])
        with self.assertRaises(ValueError):
            self.manager.receipt(*stale)
        self.assertIs(self.manager.receipt(*current), True)

    def test_expired_receipt_before_dispatch(self):
        stale = self.dispatch()
        self.t += 601
        with self.assertRaises(ValueError):
            self.manager.receipt(*stale)

    def test_stop_persists_and_fences_late_receipt(self):
        pending = self.dispatch()
        self.manager.stop()
        self.restart()
        self.t += 601
        self.assertEqual(self.manager.next()["action"], "stopped")
        with self.assertRaises(ValueError):
            self.manager.receipt(*pending)
        with self.assertRaises(ValueError):
            self.manager.reserve("worker-2")


if __name__ == "__main__":
    unittest.main()
