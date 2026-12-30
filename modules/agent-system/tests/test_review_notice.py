"""A review interruption must not create a second assignment."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_delivery import CFG, KEY, REV, NEW_REV, action, delivery, uid


def failed(*_):
    raise delivery.SubmissionUncertain()


def busy(*_):
    raise delivery.NotSubmitted("busy")


class ReviewNoticeTests(unittest.TestCase):
    def setUp(self):
        case = TemporaryDirectory()
        self.addCleanup(case.cleanup)
        self.path = Path(case.name)
        self.worker, self.card, self.link = KEY
        self.owner = uid(9)
        self.sent = []

    def handoff(self, execute=failed, *, op="send", worker=None, link=None, revision=REV,
                at=1000, owner=None):
        target = worker or self.worker
        key = (target, self.card, link or self.link)
        return action(CFG, self.path, op, key, at, interactive=True, execute=execute,
                      review=True, owner=owner or self.owner, revision=revision,
                      read_note=lambda: "Что помешает использовать это решение?")

    def notice(self, op="status", *, at=1600, worker=None, owner=None, card=None, link=None,
               revision=REV, execute=None):
        key = (owner or self.owner, card or self.card, link or self.link)
        return action(CFG, self.path, op, key, at, interactive=True,
                      execute=execute or (lambda *args: self.sent.append(args)),
                      review=True, pending_for=worker or self.worker, revision=revision)

    def test_only_on_an_uncertain_exit_and_for_this_version(self):
        self.assertEqual(self.notice("send"), "unavailable")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff(op="write")
        self.assertEqual(self.handoff(execute=self.fail), "recorded")
        for something_else in (dict(worker=uid(8)), dict(owner=uid(7)), dict(card=uid(81)),
                               dict(link=uid(82)), dict(revision=NEW_REV), dict(at=1599)):
            self.assertEqual(self.notice("send", **something_else), "unavailable")
        self.assertEqual(self.notice(), "ready")
        self.assertEqual(self.notice("send"), "deliver")
        self.assertEqual(self.notice("send", at=6000), "recorded")
        self.assertEqual(len(self.sent), 1)
        target, message = self.sent[0]
        self.assertEqual(target, self.owner)
        self.assertEqual(message.count(self.card), 1)
        self.assertEqual(message.count(self.link), 1)
        for term in (self.worker, self.owner, REV, "подтверди", "квитанц", "получил"):
            self.assertNotIn(term, message.casefold())
        # A decision on the result still has its own independent route.
        self.assertEqual(action(CFG, self.path, "status", (target, self.card, self.link),
                                5000, interactive=False, execute=None), "ready")

    def test_a_busy_successful_or_still_running_review_stays_quiet(self):
        self.assertEqual(self.handoff(execute=busy), "busy")
        self.assertEqual(self.notice("send"), "unavailable")
        def working(*_):
            self.assertEqual(self.notice("send", at=8000), "unavailable")
        self.assertEqual(self.handoff(execute=working), "deliver")
        self.assertEqual(self.notice("send", at=9000), "unavailable")
        self.assertEqual(self.sent, [])

    def test_no_retroactive_binding_on_an_old_attempt(self):
        with self.assertRaises(delivery.SubmissionUncertain):
            action(CFG, self.path, "send", KEY, 1000, interactive=True, execute=failed)
        self.assertEqual(self.handoff(execute=self.fail), "recorded")
        self.assertEqual(self.notice("send"), "unavailable")

    def test_a_late_failure_cannot_obscure_the_new_reviewer(self):
        def switch(*_):
            with self.assertRaises(delivery.SubmissionUncertain):
                self.handoff(worker=uid(6), link=uid(74), at=1001)
            raise delivery.SubmissionUncertain()
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff(execute=switch)
        self.assertEqual(self.notice("send"), "unavailable")
        self.assertEqual(self.notice("send", worker=uid(6), link=uid(74), at=1601), "deliver")
        self.assertEqual(len(self.sent), 1)

    def test_an_uncertain_notice_does_not_repeat_or_change_the_review(self):
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff()
        self.assertEqual(self.notice("send", execute=busy), "busy")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.notice("send", execute=failed)
        self.assertEqual(self.notice("send"), "recorded")
        self.assertEqual(self.handoff(execute=self.fail), "recorded")

    def test_new_assignment_cancels_the_notice_and_keeps_its_own_warning(self):
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff()
        self.assertEqual(self.notice(), "ready")
        self.assertEqual(action(CFG, self.path, "send", (self.worker, self.card, self.card),
                                1600, interactive=True, execute=lambda *_: None,
                                owner=self.owner, revision=NEW_REV), "deliver")
        self.assertEqual(self.notice("send", at=2200), "unavailable")
        self.assertEqual(action(CFG, self.path, "status", (self.owner, self.card, self.card),
                                2200, interactive=False, execute=None,
                                pending_for=self.worker, revision=NEW_REV), "ready")

    def test_bad_destinations_are_not_eligible(self):
        with self.assertRaises(ValueError):
            self.handoff(link=self.card)
        desk = dict(CFG, inbox=uid(44), intake=self.worker, workguide=uid(55))
        cases = [(KEY, {}), (KEY, dict(owner=self.worker, revision=REV)),
                 (KEY, dict(owner=self.owner, revision=REV, question=True)),
                 (KEY, dict(revision=REV)), (KEY, dict(pending_for=self.owner)),
                 ((self.worker, desk["inbox"], self.link), dict(owner=self.owner, revision=REV))]
        for key, args in cases:
            with self.subTest(args=args), self.assertRaises(ValueError):
                action(desk, self.path, "send", key, 1000, interactive=True, execute=self.fail,
                       review=True, **args)
        self.assertEqual(self.sent, [])
