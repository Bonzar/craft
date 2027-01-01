"""A review interruption must not create a second assignment."""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from test_delivery import CFG, KEY, REV, NEW_REV, accepted, action, capture, delivery, uid


def failed(*_):
    raise delivery.SubmissionUncertain()


def busy(*_):
    raise delivery.NotSubmitted("busy")


def checked_action(config, state, op, key, now, **kw):
    """Model a client that reads status first. Delayed tests pass their own snapshot."""
    route = kw.get("review") and kw.get("pending_for") is None
    if route and op in {"send", "write"} and "snapshot" not in kw:
        ticket = action(config, state, "status", key, now, interactive=False, execute=None,
                        review=True, revision=kw.get("revision"), owner=kw.get("owner"),
                        no_notice=kw.get("no_notice", False) or
                        (kw.get("recorded_only", False) and kw.get("owner") is None))
        kw["snapshot"] = ticket.partition(" ")[2]
    result = action(config, state, op, key, now, **kw)
    return result.partition(" ")[0] if route and op == "status" else result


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
        return checked_action(CFG, self.path, op, key, at, interactive=True, execute=execute,
                      review=True, owner=owner or self.owner, revision=revision,
                      read_note=lambda: "Что помешает использовать это решение?")

    def notice(self, op="status", *, at=1600, worker=None, owner=None, card=None, link=None,
               revision=REV, execute=None):
        key = (owner or self.owner, card or self.card, link or self.link)
        return checked_action(CFG, self.path, op, key, at, interactive=True,
                      execute=execute or capture(self.sent),
                      review=True, pending_for=worker or self.worker, revision=revision)

    def test_only_on_an_uncertain_exit_and_for_this_version(self):
        self.assertEqual(self.notice("send"), "unavailable")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff(op="write")
        self.assertEqual(self.handoff(op="status"), "ready")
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
        for term in (self.worker, self.owner, REV, "подтверди", "квитанц", "получил",
                     "просьба не дошла"):
            self.assertNotIn(term, message.casefold())
        # A decision on the result still has its own independent route.
        self.assertEqual(checked_action(CFG, self.path, "status", (target, self.card, self.link),
                                5000, interactive=False, execute=None), "ready")

    def test_legacy_code_zero_allows_retry_without_sending_a_retroactive_alert(self):
        self.assertEqual(self.handoff(execute=accepted), "deliver")
        with sqlite3.connect(self.path / "handover.sqlite") as db:
            db.execute("UPDATE delivery_outcome SET result='success'")
        db.close()
        self.assertEqual(self.handoff(op="status", at=1650), "ready")
        self.assertEqual(self.notice("send", at=1650), "unavailable")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff(execute=lambda *_: None, at=1651)
        self.assertEqual(self.notice("send", at=1652), "deliver")
        self.assertEqual(self.notice("send", at=1653), "recorded")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.handoff(execute=accepted, at=1654), "deliver")
        self.assertEqual(self.notice("send", at=1655), "unavailable")

    def test_a_busy_successful_or_still_running_review_stays_quiet(self):
        self.assertEqual(self.handoff(execute=busy), "busy")
        self.assertEqual(self.notice("send"), "unavailable")
        def working(*_):
            self.assertEqual(self.notice("send", at=8000), "unavailable")
            return "accepted"
        self.assertEqual(self.handoff(execute=working), "deliver")
        self.assertEqual(self.notice("send", at=9000), "unavailable")
        self.assertEqual(self.sent, [])

    def test_no_retroactive_binding_on_an_old_attempt(self):
        with self.assertRaises(delivery.SubmissionUncertain):
            checked_action(CFG, self.path, "send", KEY, 1000, interactive=True, execute=failed)
        self.assertEqual(self.handoff(op="status"), "ready")
        self.assertEqual(self.notice("send"), "unavailable")

    def delay_outcome(self, refusal, after_launch):
        """Delay processing of one error after the real launch fence is down.

        A replacement cannot run *during* the old launch any more. A late
        failure after admission still must not damage a newer assignment.
        """
        from unittest.mock import patch
        original = delivery.launch
        def one(*args):
            return refusal(*args)
        def delayed(guard, execute, target, body):
            try:
                return original(guard, execute, target, body)
            finally:
                if execute is one:
                    after_launch()
        patcher = patch.object(delivery, "launch", delayed)
        patcher.start()
        self.addCleanup(patcher.stop)
        return one

    def test_a_late_failure_cannot_obscure_the_new_reviewer(self):
        def switch():
            with self.assertRaises(delivery.SubmissionUncertain):
                self.handoff(worker=uid(6), link=uid(74), at=1001)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff(execute=self.delay_outcome(failed, switch))
        self.assertEqual(self.notice("send"), "unavailable")
        self.assertEqual(self.notice("send", worker=uid(6), link=uid(74), at=1601), "deliver")
        self.assertEqual(len(self.sent), 1)

    def test_an_uncertain_notice_retries_without_changing_the_review(self):
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff()
        self.assertEqual(self.notice("send", execute=busy), "busy")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.notice("send", execute=failed)
        self.assertEqual(self.notice("send"), "deliver")
        self.assertEqual(self.notice("send"), "recorded")
        self.assertEqual(self.handoff(op="status"), "ready")

    def test_new_assignment_cancels_the_notice_and_keeps_its_own_warning(self):
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff()
        self.assertEqual(self.notice(), "ready")
        self.assertEqual(checked_action(CFG, self.path, "send", (self.worker, self.card, self.card),
                                1600, interactive=True, execute=accepted,
                                owner=self.owner, revision=NEW_REV), "deliver")
        self.assertEqual(self.notice("send", at=2200), "unavailable")
        self.assertEqual(checked_action(CFG, self.path, "status", (self.owner, self.card, self.card),
                                2200, interactive=False, execute=None,
                                pending_for=self.worker, revision=NEW_REV), "ready")

    def check_reassigned_draft(self, old_exit):
        replacement = dict(worker=uid(6), revision=NEW_REV)
        calls = []

        def compose():
            with self.assertRaises(delivery.SubmissionUncertain):
                self.handoff(**replacement, at=1050)
            self.assertEqual(self.notice(at=1649, **replacement), "unavailable")
            self.assertEqual(self.notice(at=1650, **replacement), "ready")
            return "Проверь прежнюю версию."

        def stale(*args):
            calls.append(args[0])
            old_exit(*args)

        self.assertEqual(checked_action(CFG, self.path, "write", KEY, 1651, interactive=True,
                                execute=stale, read_note=compose, review=True,
                                owner=self.owner, revision=REV), "unavailable")
        self.assertEqual(calls, [])
        self.assertEqual(self.handoff(op="status"), "ready")
        self.assertEqual(self.notice(at=2251), "unavailable")
        self.assertEqual(self.notice(at=2251, **replacement), "ready")
        self.assertEqual(self.notice("send", at=2251, **replacement), "deliver")
        self.assertEqual(self.notice("send", at=2252, **replacement), "recorded")
        self.assertEqual([dest for dest, _ in self.sent], [self.owner])

    def test_old_draft_never_calls_busy_reviewer(self):
        self.check_reassigned_draft(busy)

    def test_old_draft_never_calls_uncertain_reviewer(self):
        self.check_reassigned_draft(failed)

    def test_recheck_after_launch_guard_even_if_replacement_was_released(self):
        def replace():
            self.assertEqual(self.handoff(worker=uid(6), revision=NEW_REV,
                                          at=1050, execute=busy), "busy")
            return True

        self.assertEqual(checked_action(CFG, self.path, "write", KEY, 1060, interactive=True,
                                execute=lambda *_: self.fail("stale draft launched"),
                                read_note=lambda: "Проверь.",
                                owner=self.owner, revision=REV, review=True,
                                can_launch=replace), "unavailable")
        self.assertEqual(self.handoff(op="status"), "ready")

    def test_another_card_does_not_invalidate_a_draft(self):
        def compose():
            other = (uid(6), uid(73), self.link)
            self.assertEqual(checked_action(CFG, self.path, "send", other, 1050, interactive=True,
                                    execute=accepted, review=True,
                                    owner=self.owner, revision=NEW_REV), "deliver")
            return "Проверь."

        self.assertEqual(checked_action(CFG, self.path, "write", KEY, 1060, interactive=True,
                                execute=capture(self.sent), read_note=compose,
                                owner=self.owner, revision=REV, review=True), "deliver")
        self.assertEqual([dest for dest, _ in self.sent], [self.worker])

    def unexpected(self, *_):
        self.fail("unexpected launch")

    def test_fallback_keeps_draft_guard_in_all_four_combinations(self):
        # Both routes identify a review, even without a verified owner chat.
        b = uid(6)
        for i, (old_quiet, new_quiet) in enumerate(((True, True), (True, False),
                                                    (False, True), (False, False))):
            with self.subTest(old_quiet=old_quiet, new_quiet=new_quiet):
                card = uid(310 + i)
                old, new = (self.worker, card, self.link), (b, card, self.link)
                def route(quiet):
                    return {"no_notice": True} if quiet else {"owner": self.owner}
                def compose():
                    with self.assertRaises(delivery.SubmissionUncertain):
                        checked_action(CFG, self.path, "send", new, 1050, interactive=True,
                               execute=failed, review=True, revision=NEW_REV, **route(new_quiet))
                    return "Проверь прежний вариант."
                self.assertEqual(checked_action(CFG, self.path, "write", old, 1100, interactive=True,
                                        execute=self.unexpected, read_note=compose, review=True,
                                        revision=REV, **route(old_quiet)), "unavailable")
                self.assertEqual(checked_action(CFG, self.path, "status", old, 1101,
                                        interactive=False, execute=None), "ready")
                self.assertEqual(self.notice(at=1700, card=card), "unavailable")
                current = dict(card=card, worker=b, revision=NEW_REV)
                self.assertEqual(self.notice(at=1649, **current), "unavailable")
                expected = "unavailable" if new_quiet else "ready"
                self.assertEqual(self.notice(at=1650, **current), expected)
                self.assertEqual(self.notice("send", at=1651, **current),
                                 "unavailable" if new_quiet else "deliver")
                self.assertEqual(self.notice("send", at=1652, **current),
                                 "unavailable" if new_quiet else "recorded")
        self.assertEqual([who for who, _ in self.sent], [self.owner, self.owner])

    def test_no_notice_replaces_old_route_but_does_not_bind_later(self):
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff()
        self.assertEqual(self.notice(), "ready")
        b = uid(6)
        with self.assertRaises(delivery.SubmissionUncertain):
            checked_action(CFG, self.path, "write", (b, self.card, self.link), 1601,
                   interactive=True, execute=failed, read_note=lambda: "Проверь.",
                   review=True, no_notice=True, revision=NEW_REV)
        self.assertEqual(self.notice("send", at=2201), "unavailable")
        self.assertEqual(self.handoff(worker=b, at=2202, revision=NEW_REV,
                                     op="status"), "ready")
        self.assertEqual(self.notice("send", at=2802, worker=b, revision=NEW_REV),
                         "unavailable")
        self.assertEqual(self.sent, [])

    def test_busy_before_reservation_invalidates_draft_without_recording(self):
        from unittest.mock import patch
        b = uid(6)
        def compose():
            with patch.object(delivery, "claim_chat", return_value=False):
                self.assertEqual(self.handoff(worker=b, revision=NEW_REV, at=1010,
                                              execute=self.unexpected), "busy")
            return "Проверь."
        self.assertEqual(checked_action(CFG, self.path, "write", KEY, 1020, interactive=True,
                                execute=self.unexpected, read_note=compose, review=True,
                                owner=self.owner, revision=REV), "unavailable")
        for who, stamp in ((self.worker, REV), (b, NEW_REV)):
            self.assertEqual(self.handoff(op="status", worker=who, revision=stamp,
                                          at=1700), "ready")
            self.assertEqual(self.notice(at=1700, worker=who, revision=stamp), "unavailable")
        self.assertEqual(self.handoff(worker=b, revision=NEW_REV, at=1701,
                                     execute=accepted), "deliver")

    def test_busy_replacement_retires_an_already_ready_notice(self):
        from unittest.mock import patch
        b = uid(6)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff()
        self.assertEqual(self.notice(), "ready")
        with patch.object(delivery, "claim_chat", return_value=False):
            self.assertEqual(self.handoff(worker=b, revision=NEW_REV, at=1601,
                                          execute=self.unexpected), "busy")
        self.assertEqual(self.notice("send", at=1602), "unavailable")
        self.assertEqual(self.notice(at=2201, worker=b, revision=NEW_REV), "unavailable")
        self.assertEqual(self.handoff(op="status"), "recorded")
        self.assertEqual(self.handoff(op="status", worker=b, revision=NEW_REV), "ready")
        self.assertEqual(self.sent, [])

    def test_no_notice_is_an_explicit_review_only(self):
        for options in ({}, dict(review=True), dict(revision=REV),
                        dict(review=True, revision=REV, owner=self.owner),
                        dict(review=True, revision=REV, pending_for=self.owner),
                        dict(review=True, revision=REV, question=True),
                        dict(review=True, revision="yesterday")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                checked_action(CFG, self.path, "send", KEY, 1000, interactive=True,
                       execute=self.unexpected, no_notice=True, **options)
        self.assertEqual(self.handoff(op="status"), "ready")

    def test_recorded_return_closes_outdated_drafts_without_resending(self):
        from unittest.mock import patch
        b = uid(6)
        modes = [("write", dict(no_notice=True)), ("send", dict(no_notice=True)),
                 ("write", dict(owner=self.owner)), ("send", dict(owner=self.owner)),
                 ("write", dict(recorded_only=True))]
        for i, (op, opts) in enumerate(modes):
            with self.subTest(op=op, opts=opts):
                card = uid(430 + i)
                prior = (b, card, self.link)
                draft = (self.worker, card, self.link)
                with self.assertRaises(delivery.SubmissionUncertain):
                    checked_action(CFG, self.path, "send", prior, 1000, interactive=True,
                           execute=failed, review=True, owner=self.owner, revision=REV)
                self.assertEqual(self.notice(card=card, worker=b), "ready")
                def compose():
                    with patch.object(delivery, "claim_chat", side_effect=self.unexpected):
                        seen = checked_action(CFG, self.path, op, prior, 1651, interactive=True,
                                      execute=self.unexpected, read_note=self.unexpected,
                                      review=True, revision=NEW_REV, **opts)
                    self.assertEqual(seen, "recorded")
                    return "Проверь."
                self.assertEqual(checked_action(CFG, self.path, "write", draft, 1652, interactive=True,
                                        execute=self.unexpected, read_note=compose,
                                        review=True, owner=self.owner, revision=REV),
                                 "unavailable")
                self.assertEqual(checked_action(CFG, self.path, "status", draft, 1653, interactive=False,
                                        execute=None), "ready")
                self.assertEqual(checked_action(CFG, self.path, "status", prior, 1653, interactive=False,
                                        execute=None, elapsed=True), "recorded 653")
                for stamp in (REV, NEW_REV):
                    self.assertEqual(self.notice("send", card=card, worker=b,
                                                 revision=stamp, at=2300), "unavailable")

    def test_unchanged_or_retired_review_cannot_remove_current_warning(self):
        b = uid(6)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff(worker=b)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff(at=1010, revision=NEW_REV)
        def observe(who, stamp, op="write", **options):
            return checked_action(CFG, self.path, op, (who, self.card, self.link), 1700,
                          interactive=True, execute=self.unexpected, read_note=self.unexpected,
                          review=True, revision=stamp, **options)
        later = "2025-09-10T08:02:00.000+03:00"
        # Missing the optional return address does not change the reviewer.
        # The failed send can retry. Observation alone must not send or
        # silently retire the outstanding notice.
        self.assertEqual(observe(self.worker, NEW_REV, "status", no_notice=True), "ready")
        self.assertEqual(observe(self.worker, NEW_REV, recorded_only=True), "unavailable")
        self.assertEqual(self.notice(at=1701, revision=NEW_REV), "ready")
        for op in ("write", "send"):
            self.assertEqual(observe(b, REV, op, no_notice=True), "recorded")
            self.assertEqual(self.notice(at=1701, revision=NEW_REV), "ready")
        self.assertEqual(observe(b, later, "status", no_notice=True), "recorded")
        self.assertEqual(observe(b, later, recorded_only=True, can_launch=lambda: False),
                         "unavailable")
        self.assertEqual(self.notice(at=1701, revision=NEW_REV), "ready")

        def paused_while_waiting():
            (self.path / "paused").touch()
            return True

        self.assertEqual(observe(b, later, recorded_only=True, can_launch=paused_while_waiting),
                         "paused")
        (self.path / "paused").unlink()
        self.assertEqual(self.notice(at=1701, revision=NEW_REV), "ready")
        self.assertEqual(observe(b, later, recorded_only=True), "recorded")
        self.assertEqual(self.notice(at=1701, revision=NEW_REV), "unavailable")
        self.assertEqual(self.notice(at=2400, worker=b, revision=later), "unavailable")
        self.assertEqual(self.sent, [])

    def test_observation_never_sends_if_receipt_is_missing_or_vanishes(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        def observe(guard=None):
            return checked_action(CFG, self.path, "write", KEY, 1700, interactive=True,
                          execute=self.unexpected, read_note=self.unexpected, review=True,
                          revision=NEW_REV, recorded_only=True, can_launch=guard)
        self.assertEqual(observe(), "unavailable")
        self.assertEqual(self.handoff(op="status"), "ready")
        reserved, release = Event(), Event()
        def not_started(*_):
            reserved.set()
            self.assertTrue(release.wait(5))
            raise delivery.NotSubmitted("busy")
        with ThreadPoolExecutor(max_workers=1) as pool:
            attempt = pool.submit(self.handoff, execute=not_started)
            def lose_receipt():
                release.set()
                self.assertEqual(attempt.result(timeout=5), "busy")
                return True
            try:
                self.assertTrue(reserved.wait(5))
                self.assertEqual(observe(lose_receipt), "unavailable")
            finally:
                release.set()
        self.assertEqual(self.handoff(op="status"), "ready")

    def test_late_write_cannot_reactivate_an_intermediate_receipt(self):
        b = uid(6)
        def compose():
            with self.assertRaises(delivery.SubmissionUncertain):
                self.handoff()
            with self.assertRaises(delivery.SubmissionUncertain):
                self.handoff(worker=b, revision=NEW_REV, at=1100)
            return "Проверь."
        self.assertEqual(checked_action(CFG, self.path, "write", KEY, 1200, interactive=True,
                                execute=self.unexpected, read_note=compose,
                                review=True, owner=self.owner, revision=REV), "unavailable")
        self.assertEqual(self.notice(at=1700, worker=b, revision=NEW_REV), "ready")

    def test_recorded_only_cannot_be_an_unchecked_send(self):
        for op, extra in (("send", dict(review=True)), ("status", dict(review=True)),
                          ("write", {}), ("write", dict(review=True, question=True)),
                          ("write", dict(review=True, no_notice=True, owner=self.owner)),
                          ("write", dict(review=True, owner=self.worker)),
                          ("write", dict(review=True, pending_for=self.owner))):
            with self.subTest(op=op, extra=extra), self.assertRaises(ValueError):
                checked_action(CFG, self.path, op, KEY, 1000, interactive=True, execute=self.unexpected,
                       recorded_only=True, revision=REV, read_note=self.unexpected, **extra)
        self.assertEqual(self.handoff(op="status"), "ready")

    def test_quiet_pre_submission_failures_do_not_retire_a_live_route(self):
        def handoff(execute, at):
            return checked_action(CFG, self.path, "send", KEY, at, interactive=True,
                          execute=execute, review=True, no_notice=True, revision=REV)
        for at in (1000, 1010, 1020):
            self.assertEqual(handoff(busy, at), "busy")
            self.assertEqual(self.handoff(op="status"), "ready")
        self.assertEqual(handoff(accepted, 1030), "deliver")
        self.assertEqual(handoff(self.unexpected, 1040), "recorded")
        self.assertEqual(self.notice(at=1700), "unavailable")

    def check_withdrawn_reservation(self, draft, recorded_only):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        reserved, release, opened, finish = (Event() for _ in range(4))
        b = uid(6)
        prior = (b, self.card, self.link)
        last = "2025-09-10T08:12:00.000+03:00"
        def held():
            reserved.set()
            self.assertTrue(release.wait(8))
        def compose():
            opened.set()
            self.assertTrue(finish.wait(8))
            return "Прежняя просьба."
        def old_draft():
            return checked_action(CFG, self.path, "write", KEY, 1800, interactive=True,
                          review=True, revision=NEW_REV, owner=self.owner,
                          read_note=compose, execute=self.unexpected)
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempt = pool.submit(self.handoff, worker=b, execute=self.delay_outcome(busy, held))
            try:
                self.assertTrue(reserved.wait(8))
                if draft:
                    editor = pool.submit(old_draft)
                    self.assertTrue(opened.wait(8))
                else:
                    with self.assertRaises(delivery.SubmissionUncertain):
                        self.handoff(at=1050, revision=NEW_REV)
                    self.assertEqual(self.notice(at=1650, revision=NEW_REV), "ready")
                self.assertEqual(self.handoff(worker=b, op="status"),
                                 "busy" if draft else "recorded")
                def withdraw():
                    release.set()
                    self.assertEqual(attempt.result(timeout=8), "busy")
                    return True
                options = {"recorded_only": True} if recorded_only else {"no_notice": True}
                observed = checked_action(CFG, self.path, "write", prior, 1700, interactive=True,
                                  execute=self.unexpected, read_note=self.unexpected,
                                  review=True, revision=last, can_launch=withdraw, **options)
                self.assertEqual(observed, "unavailable")
                finish.set()
                if draft:
                    self.assertEqual(editor.result(timeout=8), "unavailable")
            finally:
                release.set()
                finish.set()
        self.assertEqual(self.handoff(op="status", worker=b, revision=last), "ready")
        self.assertEqual(self.handoff(op="status", revision=NEW_REV),
                         "ready" if draft else "recorded")
        self.assertEqual(self.notice("send", revision=NEW_REV, at=2500), "unavailable")
        self.assertEqual(self.notice("send", worker=b, revision=last, at=2500), "unavailable")
        self.assertEqual(self.sent, [])

    def test_missing_reservation_stops_the_other_open_draft(self):
        self.check_withdrawn_reservation(draft=True, recorded_only=True)

    def test_missing_reservation_cancels_the_previous_warning(self):
        self.check_withdrawn_reservation(draft=False, recorded_only=True)

    def test_write_that_saw_a_receipt_cannot_ignore_a_reassignment(self):
        self.check_withdrawn_reservation(draft=True, recorded_only=False)

    def test_observation_does_not_override_a_newer_concurrent_assignment(self):
        b = uid(6)
        def newer_assignment():
            with self.assertRaises(delivery.SubmissionUncertain):
                self.handoff(at=1050, revision=NEW_REV)
            return True
        self.assertEqual(checked_action(CFG, self.path, "write", (b, self.card, self.link),
                                1060, interactive=True, review=True, recorded_only=True,
                                revision=REV, execute=self.unexpected, read_note=self.unexpected,
                                can_launch=newer_assignment), "unavailable")
        self.assertEqual(self.notice(revision=NEW_REV, at=1649), "unavailable")
        self.assertEqual(self.notice(revision=NEW_REV, at=1650), "ready")
        self.assertEqual(self.notice("send", revision=NEW_REV, at=1650), "deliver")
        self.assertEqual(self.notice("send", revision=NEW_REV, at=1651), "recorded")

    def test_snapshot_cannot_move_between_cards_people_versions_or_modes(self):
        opts = dict(review=True, revision=REV, owner=self.owner)
        result = action(CFG, self.path, "status", KEY, 900, interactive=False,
                        execute=None, **opts)
        state, mark = result.split()
        self.assertEqual(state, "ready")
        for target in (KEY, (uid(6), self.card, self.link),
                       (self.worker, uid(810), self.link), (*KEY[:2], uid(811))):
            for route in (opts, dict(opts, owner=uid(8)), dict(opts, revision=NEW_REV),
                          dict(review=True, no_notice=True, revision=REV)):
                if target == KEY and route == opts:
                    continue
                with self.subTest(target=target, route=route):
                    self.assertEqual(action(CFG, self.path, "write", target, 901,
                                            interactive=True, read_note=self.unexpected,
                                            execute=self.unexpected, snapshot=mark, **route),
                                     "unavailable")
        for val in (None, "", mark + "0"):
            self.assertEqual(action(CFG, self.path, "send", KEY, 902, interactive=True,
                                    execute=self.unexpected, snapshot=val, **opts), "unavailable")
        self.assertEqual(action(CFG, self.path, "write", KEY, 903, interactive=True,
                                recorded_only=True, execute=self.unexpected,
                                snapshot=mark, **opts), "unavailable")
        self.assertEqual(action(CFG, self.path, "send", KEY, 904, interactive=True,
                                execute=accepted, snapshot=mark, **opts), "deliver")
        self.assertEqual(action(CFG, self.path, "send", KEY, 905, interactive=True,
                                execute=self.unexpected, snapshot=mark, **opts), "unavailable")

    def test_change_between_status_and_write_or_send_preserves_new_reviewer(self):
        b = uid(6)
        route = dict(review=True, owner=self.owner, revision=REV)
        state, mark = action(CFG, self.path, "status", KEY, 1000, interactive=False,
                             execute=None, **route).split()
        self.assertEqual(state, "ready")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.handoff(worker=b, at=1010, revision=NEW_REV)
        for op in ("write", "send"):
            self.assertEqual(action(CFG, self.path, op, KEY, 1020, interactive=True,
                                    execute=self.unexpected, read_note=self.unexpected,
                                    snapshot=mark, **route), "unavailable")
        self.assertEqual(self.notice(worker=b, revision=NEW_REV, at=1610), "ready")

    def test_return_snapshot_precedes_the_first_write_read(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        reserved, release = Event(), Event()
        b, c = uid(6), uid(7)
        prior = (b, self.card, self.link)
        def held():
            reserved.set()
            self.assertTrue(release.wait(8))
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempt = pool.submit(self.handoff, worker=b, execute=self.delay_outcome(busy, held))
            try:
                self.assertTrue(reserved.wait(8))
                with self.assertRaises(delivery.SubmissionUncertain):
                    self.handoff(at=1050, revision=NEW_REV)
                self.assertEqual(self.notice(at=1650, revision=NEW_REV), "ready")
                back = "2025-09-10T08:12:00.000+03:00"
                newer = "2025-09-10T08:13:00.000+03:00"
                state, mark = action(CFG, self.path, "status", prior, 1700,
                                     interactive=False, execute=None, review=True,
                                     revision=back, no_notice=True).split()
                self.assertEqual(state, "recorded")
                later = pool.submit(self.handoff, worker=c, revision=newer, at=1710)
                with self.assertRaises(delivery.SubmissionUncertain):
                    later.result(timeout=8)
                def withdraw():
                    release.set()
                    return True
                for _ in range(2):
                    self.assertEqual(action(CFG, self.path, "write", prior, 1720,
                                            interactive=True, recorded_only=True, review=True,
                                            snapshot=mark, revision=back, can_launch=withdraw,
                                            read_note=self.unexpected, execute=self.unexpected),
                                     "unavailable")
                    release.set()
                    self.assertEqual(attempt.result(timeout=8), "busy")
            finally:
                release.set()
        self.assertEqual(self.notice(at=2309, worker=c, revision=newer), "unavailable")
        self.assertEqual(self.notice(at=2310, worker=c, revision=newer), "ready")
        self.assertEqual(self.notice("send", at=2310, worker=c, revision=newer), "deliver")
        self.assertEqual(self.notice("send", at=2311, worker=c, revision=newer), "recorded")
        self.assertEqual(self.notice(at=2400, revision=NEW_REV), "unavailable")
        self.assertEqual(len(self.sent), 1)

    def test_observation_token_never_becomes_a_fresh_submission(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        reserved, release = Event(), Event()
        def held(*_):
            reserved.set()
            self.assertTrue(release.wait(8))
            raise delivery.NotSubmitted("busy")
        with ThreadPoolExecutor(max_workers=1) as pool:
            attempt = pool.submit(self.handoff, execute=held)
            try:
                self.assertTrue(reserved.wait(8))
                state, mark = action(CFG, self.path, "status", KEY, 1010, interactive=False,
                                     execute=None, review=True, owner=self.owner,
                                     revision=NEW_REV).split()
                self.assertEqual(state, "recorded")
            finally:
                release.set()
            self.assertEqual(attempt.result(timeout=8), "busy")
        for op in ("send", "write"):
            self.assertEqual(action(CFG, self.path, op, KEY, 1030, interactive=True,
                                    execute=self.unexpected, read_note=self.unexpected,
                                    review=True, owner=self.owner, revision=NEW_REV,
                                    snapshot=mark), "unavailable")
        self.assertEqual(self.handoff(op="status", revision=NEW_REV), "ready")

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
                checked_action(desk, self.path, "send", key, 1000, interactive=True, execute=self.fail,
                       review=True, **args)
        self.assertEqual(self.sent, [])
