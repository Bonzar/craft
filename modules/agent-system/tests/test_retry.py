"""Retry the message to an existing worker, never assign the work twice."""
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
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
            return "accepted"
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
        self.assertEqual(self.call(outcome=True), "accepted")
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
        self.assertEqual(self.call(outcome=True), "accepted")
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
        self.assertEqual(self.call(outcome=True), "accepted")
        self.assertEqual(self.call("send", (uid(8), *KEY[1:]), 2000,
                                   review=True, pending_for=KEY[0], revision=REV), "unavailable")
        self.assertEqual(len(self.sent), 2)

    def test_discussion_is_not_an_assignment_or_an_independent_review(self):
        from itertools import product
        cases = product(("write", "send"), ("write", "send"), (False, True),
                        ("assign", "review"))
        for i, (first, second, interrupted, purpose) in enumerate(cases):
            with self.subTest(first=first, second=second, failed=interrupted, purpose=purpose):
                worker, peer, card, source = uid(6), uid(5), uid(1400+i), uid(1500+i)
                task, material = (worker, card, card), (peer, card, source)
                options = dict(assign=True, owner=peer, revision=REV)
                stale = self.ticket(task, **options)
                self.assertEqual(self.call("send", task, snapshot=stale, **options), "deliver")
                if interrupted:
                    with self.assertRaises(delivery.SubmissionUncertain):
                        self.call(first, material, 1010, error=delivery.SubmissionUncertain())
                else:
                    self.assertEqual(self.call(first, material, 1010), "deliver")
                offer = (dict(assign=True) if purpose == "assign" else
                         dict(review=True, owner=uid(8), revision=NEW_REV))
                if second == "write":
                    offer["sender"] = worker
                ticket = self.ticket(material, **offer)
                before = len(self.sent)
                self.assertEqual(self.call(second, material, 2010, snapshot=ticket, **offer),
                                 "deliver")
                self.assertEqual(len(self.sent), before + 1)
                self.assertEqual(self.sent[-1][0], peer)
                self.assertIn("blockId=" + source, self.sent[-1][1])
                self.assertEqual(self.call(key=material, **offer).split()[0], "recorded")
                self.assertEqual(self.call(key=material, outcome=True), "accepted")
                self.assertEqual(self.call("send", task, snapshot=stale, **options),
                                 "unavailable")
                self.assertEqual(self.call(key=(peer, card, card), at=2011, pending_for=worker,
                                           revision=REV), "unavailable")

    def test_review_after_discussion_has_its_own_start_and_notice(self):
        worker, card, source = KEY
        owner = uid(7)
        self.assertEqual(self.call("write", KEY, 1000), "deliver")
        offer = dict(review=True, owner=owner, revision=NEW_REV)
        notice = dict(review=True, pending_for=worker, revision=NEW_REV)
        token = self.ticket(KEY, **offer)
        self.assertEqual(self.call(key=KEY, outcome=True), "accepted")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", KEY, 2000, snapshot=token, **offer,
                      error=delivery.SubmissionUncertain())
        self.assertEqual(self.call(key=KEY, outcome=True), "uncertain")
        self.assertEqual(self.call(key=(owner, card, source), at=2599, **notice), "unavailable")
        self.assertEqual(self.call(key=(owner, card, source), at=2600, **notice), "ready")
        retry = self.ticket(KEY, **offer)
        self.assertEqual(self.call("write", KEY, 2601, snapshot=retry, **offer), "deliver")
        self.assertEqual(self.call(key=(owner, card, source), at=2602, **notice), "unavailable")

    def test_legacy_material_does_not_mask_first_decision_or_arm_a_review_early(self):
        for i, purpose in enumerate(("assign", "review")):
            peer, worker, owner, card, source = uid(5), uid(6), uid(7), uid(2900+i), uid(3100+i)
            material = peer, card, source
            self.call()
            with sqlite3.connect(self.state / "handover.sqlite") as db:
                db.execute("INSERT INTO handover VALUES(?,?,?,?,NULL,0)", (worker, card, card, 50))
                db.execute("INSERT INTO handover VALUES(?,?,?,?,NULL,0)", (*material, 100))
                db.execute("INSERT INTO notice_target VALUES(?,?,?,?)", (card, worker, peer, REV))
            self.assertEqual(self.call(key=material, outcome=True), "unknown")
            opts = (dict(assign=True) if purpose == "assign" else
                    dict(review=True, owner=owner, revision=REV))
            token = self.ticket(material, **opts)
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("send", material, 1010, snapshot=token, **opts,
                          error=delivery.SubmissionUncertain())
            if purpose == "review":
                warning = dict(key=(owner, card, source), review=True, pending_for=peer, revision=REV)
                self.assertEqual(self.call(at=1609, **warning), "unavailable")
                self.assertEqual(self.call(at=1610, **warning), "ready")
            self.assertEqual(self.call("write", material, 1620, **opts,
                                       snapshot=self.ticket(material, **opts)), "deliver")
            self.assertEqual(self.call(key=material, **opts).split()[0], "recorded")
            self.assertEqual(self.call(key=material, outcome=True), "accepted")

    def test_busy_first_request_does_not_look_delivered_on_rollback(self):
        from unittest.mock import patch
        for i, opts in enumerate((dict(assign=True), dict(review=True, revision=REV, owner=uid(8)))):
            key = uid(5), uid(3300+i), uid(3400+i)
            self.assertEqual(self.call("write", key, 100), "deliver")
            token = self.ticket(key, **opts)
            with patch.object(delivery, "claim_chat", return_value=False):
                self.assertEqual(self.call("send", key, 200, snapshot=token, **opts), "busy")
            # The pre-upgrade client uses this exact query. A discussion
            # is no proof of delivery of the newly confirmed request.
            with sqlite3.connect(self.state / "handover.sqlite") as db:
                self.assertIsNone(db.execute("SELECT sent FROM handover WHERE recipient=? AND "
                                             "card=? AND source=?", key).fetchone())
            self.assertEqual(self.call("write", key, 220, snapshot=self.ticket(key, **opts),
                                       **opts), "deliver")

    def test_edit_before_local_busy_preserves_warning_on_the_current_stamp(self):
        from unittest.mock import patch
        worker, owner, card, source = uid(5), uid(7), uid(3710), uid(3810)
        key = worker, card, source
        old = dict(review=True, revision=REV, owner=owner)
        new = dict(old, revision=NEW_REV, repeat=True)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", key, snapshot=self.ticket(key, **old),
                      error=delivery.SubmissionUncertain(), **old)
        token = self.ticket(key, **new)
        with patch.object(delivery, "claim_chat", return_value=False):
            self.assertEqual(self.call("write", key, 1599, **new, sender=owner, snapshot=token),
                             "busy")
        warning = dict(key=(owner, card, source), review=True, pending_for=worker, revision=NEW_REV)
        self.assertEqual(self.call(at=1599, **warning), "unavailable")
        self.assertEqual(self.call(at=1600, **warning), "ready")
        self.assertEqual(self.call(at=1610, **dict(warning, revision=REV)), "unavailable")
        self.assertEqual(self.call("send", key, 1611, **new, snapshot=token), "unavailable")
        self.assertEqual(self.call("send", key, 1612, **new, snapshot=self.ticket(key, **new)),
                         "deliver")
        self.assertEqual(self.call(at=1613, **warning), "unavailable")

    def test_busy_during_owner_change_disables_a_prepared_warning(self):
        from unittest.mock import patch
        worker, owner, other, card, source = uid(5), uid(7), uid(8), uid(3901), uid(3951)
        key, notice = (worker, card, source), (owner, card, source)
        old = dict(review=True, revision=REV, owner=owner)
        new = dict(review=True, revision=NEW_REV, owner=other, repeat=True)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", key, snapshot=self.ticket(key, **old),
                      error=delivery.SubmissionUncertain(), **old)
        warn = dict(pending_for=worker, revision=REV, review=True)
        self.assertEqual(self.call(key=notice, at=1600, **warn), "ready")
        ticket = self.ticket(key, **new)
        with patch.object(delivery, "claim_chat", return_value=False):
            self.assertEqual(self.call("send", key, 1601, **new, snapshot=ticket), "busy")
        self.assertEqual(self.call("send", notice, 1602, **warn), "unavailable")
        self.assertEqual(self.call(key=(other, card, source), at=1603, pending_for=worker,
                                   revision=NEW_REV, review=True), "unavailable")
        self.assertEqual(self.call(key=key, outcome=True), "uncertain")
        self.assertEqual(len(self.sent), 1)

    def test_checked_route_fences_drafts_even_if_another_message_holds_the_case(self):
        from contextlib import ExitStack
        from itertools import product
        for i, (op, change_op, bound, mode) in enumerate(product(
                ("write", "send"), ("write", "send"), ("none", "owner", "quiet"),
                ("assign", "review", "initial"))):
            worker, before, after = uid(5), uid(6), uid(7)
            card, material, report = uid(5100+i), uid(5200+i), uid(5300+i)
            if bound != "none":
                link = worker, card, material
                opts = dict(review=True, revision=REV)
                opts.update(dict(owner=before) if bound == "owner" else dict(no_notice=True))
                with self.assertRaises(delivery.SubmissionUncertain):
                    self.call("send", link, 1000, snapshot=self.ticket(link, **opts),
                              error=delivery.SubmissionUncertain(), **opts)
            old = before, card, card if mode == "initial" else report
            new = after, card, old[2]
            route = (dict(review=True, no_notice=True, revision=NEW_REV)
                     if mode == "review" else dict(assign=True))
            draft = self.ticket(old, **route)
            def change():
                with ExitStack() as guard:
                    self.assertTrue(delivery.claim_route(guard, self.state, card, exclusive=False))
                    fresh = self.ticket(new, **route)
                    self.assertEqual(self.call(change_op, new, 1100, snapshot=fresh, **route),
                                     "busy")
                    self.assertEqual(self.call(key=new, outcome=True), "ready")
                return self.note
            def fail(*_):
                self.fail("a draft for the previous owner reached admission")
            if op == "send":
                change()
            self.assertEqual(action(CFG, self.state, op, old, 1101, interactive=True, execute=fail,
                                    read_note=change, snapshot=draft, **route), "unavailable")
            self.assertEqual(self.call(key=old, outcome=True), "ready")
            self.assertEqual(self.call(change_op, new, 1110, snapshot=self.ticket(new, **route),
                                       **route), "deliver")

    def test_checked_change_while_case_is_locked_fences_incoming_notices(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from contextlib import ExitStack
        from itertools import product
        for i, (op, changed) in enumerate(product(("write", "send"),
                                                ("owner", "worker", "stamp", "material"))):
            worker, owner, card, source = uid(5), uid(7), uid(4150+i), uid(4180+i)
            key, address = (worker, card, source), (owner, card, source)
            first = dict(review=True, owner=owner, revision=REV)
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("send", key, snapshot=self.ticket(key, **first), **first,
                          error=delivery.SubmissionUncertain())
            warning = dict(review=True, pending_for=worker, revision=REV)
            started, resume = Event(), Event()
            def delay():
                started.set()
                return resume.wait(8)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(action, CFG, self.state, "send", address, 1600,
                                      interactive=True, execute=lambda *_: self.fail("stale notice"),
                                      can_launch=delay,
                                      **warning)
                try:
                    self.assertTrue(started.wait(8))
                    current = (uid(6) if changed == "worker" else worker, card,
                               uid(4220+i) if changed == "material" else source)
                    contact = uid(8) if changed == "owner" else owner
                    params = dict(review=True, revision=NEW_REV, owner=contact, repeat=True)
                    with ExitStack() as guards:
                        self.assertTrue(delivery.claim_route(guards, self.state, card,
                                                             exclusive=False))
                        token = self.ticket(current, **params)
                        self.assertEqual(self.call(op, current, 1602,
                                                   snapshot=token, **params), "busy")
                finally:
                    resume.set()
                self.assertEqual(pending.result(timeout=8), "unavailable")
            self.assertEqual(self.call(key=address, at=1603, **warning), "unavailable")
            self.assertEqual(self.call(key=(contact, card, current[2]), at=1603,
                                       review=True, pending_for=current[0], revision=NEW_REV),
                             "ready" if changed == "stamp" else "unavailable")
            self.assertEqual(self.call(op, current, 1610, **params,
                                       snapshot=self.ticket(current, **params)), "deliver")

    def test_discussing_an_open_legacy_review_keeps_its_clock_on_rollback(self):
        from unittest.mock import patch
        worker, card, source = KEY
        owner = uid(7)
        self.call()
        with sqlite3.connect(self.state / "handover.sqlite") as db:
            db.execute("INSERT INTO handover VALUES(?,?,?,?,NULL,0)", (*KEY, 1000))
            db.execute("INSERT INTO assignment_epoch VALUES(?,1)", (card,))
            db.execute("INSERT INTO review_target VALUES(?,?,?,?,?,1)",
                       (card, source, worker, owner, REV))
        other = self.ticket(KEY)
        self.assertEqual(self.call("write", at=1575, snapshot=other,
                                   error=delivery.NotSubmitted("busy")), "busy")
        updated = dict(review=True, owner=owner, revision=NEW_REV, repeat=True)
        token = self.ticket(KEY, **updated)
        with patch.object(delivery, "claim_chat", return_value=False):
            self.assertEqual(self.call("send", at=1599, snapshot=token, **updated), "busy")
        notice = dict(key=(owner, card, source), review=True,
                      pending_for=worker, revision=NEW_REV)
        self.assertEqual(self.call(at=1599, **notice), "unavailable")
        self.assertEqual(self.call(at=1600, **notice), "ready")
        self.assertEqual(self.call("send", at=1601, **notice), "deliver")
        self.assertEqual(self.call("send", at=1602, **notice), "recorded")
        with sqlite3.connect(self.state / "handover.sqlite") as db:
            self.assertEqual(db.execute("SELECT sent FROM handover WHERE recipient=? AND "
                                        "card=? AND source=?", KEY).fetchone(), (1000,))
        self.assertEqual(self.call(outcome=True), "unknown")

    def test_discussion_never_confirms_or_restarts_a_review(self):
        from unittest.mock import patch
        for i, op in enumerate(("send", "write")):
            worker, card, source = key = uid(5), uid(4080+i), uid(4100+i)
            review = dict(review=True, revision=REV, owner=uid(7))
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("send", key, snapshot=self.ticket(key, **review), **review,
                          error=delivery.SubmissionUncertain())
            self.assertEqual(self.call(op, key, 1100, snapshot=self.ticket(key)), "deliver")
            self.assertEqual(self.call(key=key, outcome=True), "uncertain")
            self.assertEqual(self.call(key=key, outcome=True, discussion=True), "accepted")
            self.assertEqual(self.call(key=key), "recorded")
            ticket = self.ticket(key, **review)
            with patch.object(delivery, "claim_chat", return_value=False):
                self.assertEqual(self.call(op, key, 1599, snapshot=ticket, **review), "busy")
            self.assertEqual(self.call(key=(uid(7), card, source), at=1600, review=True,
                                       pending_for=worker, revision=REV), "ready")
            self.assertEqual(self.call("write", key, 1610, **review,
                                       snapshot=self.ticket(key, **review)), "deliver")
            self.assertEqual(self.call(key=key, outcome=True), "accepted")
            self.assertEqual(self.call(key=(uid(7), card, source), at=1611, review=True,
                                       pending_for=worker, revision=REV), "unavailable")

    def test_continuous_review_follows_an_edit_during_admission(self):
        from itertools import product
        for i, (interrupted, change) in enumerate(product((True, False), (False, True))):
            worker, card, source = key = uid(5), uid(4300+i), uid(4400+i)
            owner = uid(7)
            updated = dict(review=True, revision=NEW_REV, repeat=True,
                           owner=uid(8) if change else owner)
            opts = dict(review=True, revision=REV, owner=owner)
            if not interrupted:
                with self.assertRaises(delivery.SubmissionUncertain):
                    self.call("send", key, 1000, snapshot=self.ticket(key, **opts),
                              error=delivery.SubmissionUncertain(), **opts)
            def before_admission(*_):
                self.assertEqual(self.call("write", key, 1050, **updated,
                                           snapshot=self.ticket(key, **updated)), "busy")
                if interrupted:
                    raise delivery.SubmissionUncertain()
                return "accepted"
            def start():
                return action(CFG, self.state, "send", key, 1010, interactive=True,
                              execute=before_admission, snapshot=self.ticket(key, **opts), **opts)
            if interrupted:
                with self.assertRaises(delivery.SubmissionUncertain):
                    start()
            else:
                self.assertEqual(start(), "deliver")
            self.assertEqual(self.call(key=key, outcome=True),
                             "uncertain" if interrupted else "accepted")
            for u in (owner, uid(8)):
                self.assertEqual(self.call(key=(u, card, source), at=1611, review=True,
                                           pending_for=worker, revision=NEW_REV),
                                 "ready" if interrupted and not change and u == owner
                                 else "unavailable")

    def test_message_during_decision_never_consumes_the_decision(self):
        route = dict(assign=True)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", snapshot=self.ticket(KEY, **route),
                      error=delivery.SubmissionUncertain(), **route)
        self.assertEqual(self.call("write", snapshot=self.ticket(KEY)), "deliver")
        self.assertEqual(self.call(outcome=True, discussion=True), "accepted")
        self.assertEqual(self.call(outcome=True), "uncertain")
        self.assertEqual(self.call("send", snapshot=self.ticket(KEY, **route), **route), "deliver")
        self.assertEqual(self.call(outcome=True), "accepted")
        self.assertEqual(self.call("send", question=True), "unavailable")
        for opts in ({}, dict(assign=True), dict(outcome=True, question=True)):
            with self.assertRaises(ValueError):
                self.call(discussion=True, **opts)

    def test_status_only_selects_a_delivery_result_without_opening_a_chat(self):
        def unexpected(*args):
            self.fail("a status query must not ask for text or start a turn")

        def status(material):
            return action(CFG, self.state, "status", KEY, 2000, interactive=False,
                          outcome=True, discussion=material, read_note=unexpected,
                          can_launch=unexpected, execute=unexpected)

        self.assertEqual(status(True), "ready")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", snapshot=self.ticket(KEY, assign=True), assign=True,
                      error=delivery.SubmissionUncertain())
        self.assertEqual(status(True), "ready")
        self.assertEqual(self.call("write", snapshot=self.ticket(KEY)), "deliver")
        with sqlite3.connect(self.state / "handover.sqlite") as db:
            before = list(db.iterdump())
            for material, expected in [(False, "uncertain"), (True, "accepted")]:
                self.assertEqual(status(material), expected)
            self.assertEqual(list(db.iterdump()), before)
        self.assertNotIn(self.note, "\n".join(before))

    def test_discussion_cannot_create_a_receipt_for_a_locally_busy_review(self):
        from unittest.mock import patch
        review = dict(review=True, revision=REV, owner=uid(7))
        with patch.object(delivery, "claim_chat", return_value=False):
            self.assertEqual(self.call("write", snapshot=self.ticket(KEY, **review), **review),
                             "busy")
        self.assertEqual(self.call("send", at=1050, snapshot=self.ticket(KEY)), "deliver")
        self.assertEqual(self.call(outcome=True), "ready")
        self.assertEqual(self.call(outcome=True, discussion=True), "accepted")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", at=1100, snapshot=self.ticket(KEY, **review), **review,
                      error=delivery.SubmissionUncertain())
        self.assertEqual(self.call(at=1699, elapsed=True), "recorded 599")
        self.assertEqual(self.call(outcome=True), "uncertain")
        self.assertEqual(self.call(outcome=True, discussion=True), "accepted")

    def test_new_discussion_on_a_legacy_link_still_allows_a_decision(self):
        self.call()
        with sqlite3.connect(self.state / "handover.sqlite") as db:
            db.execute("INSERT INTO handover VALUES(?,?,?,?,NULL,0)", (*KEY, 700))
        self.assertEqual(self.call("write"), "deliver")
        token = self.ticket(KEY, assign=True)
        self.assertEqual(self.call("send", at=1020, assign=True, snapshot=token), "deliver")
        self.assertEqual(len(self.sent), 2)
        with sqlite3.connect(self.state / "handover.sqlite") as db:
            self.assertCountEqual(db.execute("SELECT * FROM handover").fetchall(), [
                (*KEY, 1020, None, 0), (*KEY[:2], "material:" + KEY[2], 700, None, 0)])

    def test_stale_decision_after_discussion_cannot_replace_a_new_worker(self):
        peer, card, source = KEY
        self.assertEqual(self.call("send"), "deliver")
        token = self.ticket(KEY, assign=True)
        new = uid(6), card, uid(86)
        self.assertEqual(self.call("send", new, assign=True,
                                   snapshot=self.ticket(new, assign=True)), "deliver")
        self.assertEqual(self.call("send", KEY, assign=True, snapshot=token), "unavailable")
        self.assertEqual(self.call(key=KEY, outcome=True), "accepted")
        self.assertEqual(len(self.sent), 2)

    def test_busy_on_first_decision_does_not_turn_discussion_into_delivery(self):
        from unittest.mock import patch
        self.assertEqual(self.call("write"), "deliver")
        assignment = dict(assign=True)
        token = self.ticket(KEY, **assignment)
        with patch.object(delivery, "claim_chat", return_value=False):
            self.assertEqual(self.call("send", KEY, snapshot=token, **assignment), "busy")
        # The discussion succeeded, but the first actionable request is
        # still unsent. Neither version may present it as delivered.
        self.assertEqual(self.call(key=KEY, outcome=True), "ready")
        self.assertEqual(self.call("write", KEY, snapshot=self.ticket(KEY, **assignment),
                                   **assignment), "deliver")
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.call("send", KEY, snapshot=self.ticket(KEY, repeat=True,
                                   **assignment), repeat=True, **assignment), "deliver")
        self.assertEqual(len(self.sent), 3)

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

    def ticket(self, key, **kw):
        state, token = self.call(key=key, **kw).split()
        self.assertEqual(state, "ready")
        return token

    def test_pause_while_waiting_for_the_release_lock_preserves_the_request(self):
        marker = self.state / "paused"

        def admit():
            # An operator paused and inspected the unchanged installation
            # while the sender waited for its shared lock.
            marker.touch()
            return True

        for op in ("write", "send"):
            for route in (dict(assign=True), dict(review=True, owner=uid(7), revision=REV)):
                with self.subTest(op=op, route=route):
                    key = (KEY[0], uid(9130 + len(self.sent)), KEY[2])
                    before = self.ticket(key, **route)
                    count = len(self.sent)
                    try:
                        result = self.call(op, key, can_launch=admit, snapshot=before, **route)
                        self.assertEqual(result, "paused")
                        self.assertEqual(len(self.sent), count)
                        self.assertEqual(self.ticket(key, **route), before)
                    finally:
                        marker.unlink(missing_ok=True)
                    self.assertEqual(self.call(op, key, snapshot=self.ticket(key, **route),
                                               **route), "deliver")
                    self.assertEqual(len(self.sent), count + 1)

    def test_pause_at_admission_does_not_consume_the_owners_warning(self):
        route = dict(review=True, revision=REV, owner=uid(7))
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("write", snapshot=self.ticket(KEY, **route), **route,
                      error=delivery.SubmissionUncertain())
        alert = dict(key=(uid(7), *KEY[1:]), review=True, pending_for=KEY[0], revision=REV)
        marker = self.state / "paused"

        def admit():
            marker.touch()
            return True

        self.assertEqual(self.call(at=1599, **alert), "unavailable")
        self.assertEqual(self.call("send", at=1600, can_launch=admit, **alert), "paused")
        self.assertEqual(len(self.sent), 1)
        marker.unlink()
        self.assertEqual(self.call(at=1601, **alert), "ready")
        self.assertEqual(self.call("send", at=1601, **alert), "deliver")
        self.assertEqual(len(self.sent), 2)

    def returned_review(self, owner=uid(9), first=None, warn_b=False):
        # A first reviews this exact document, then B replaces A. B's
        # uncertain delivery earns a notice only until A takes it back.
        a = dict(review=True, owner=uid(7), revision=REV)
        b = dict(review=True, owner=owner if warn_b else uid(8), revision=NEW_REV)
        other = (uid(6), *KEY[1:])
        if first is None:
            self.assertEqual(self.call("send", snapshot=self.ticket(KEY, **a), **a), "deliver")
        else:
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("send", snapshot=self.ticket(KEY, **a), error=first, **a)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("write", other, 1100, snapshot=self.ticket(other, **b),
                      error=delivery.SubmissionUncertain(), **b)
        old = dict(key=(b["owner"], *KEY[1:]), pending_for=other[0], review=True, revision=NEW_REV)
        self.assertEqual(self.call(at=1700, **old), "ready")
        if warn_b:
            self.assertEqual(self.call("send", at=1800, **old), "deliver")
            self.assertEqual(self.call("send", at=1801, **old), "recorded")
        stamp = "2025-09-10T08:12:00.000+03:00"
        new = dict(review=True, revision=stamp, **(dict(owner=owner) if owner else dict(no_notice=True)))
        kind, mark = self.call(at=2000, **new).split()
        self.assertEqual(kind, "recorded")
        self.assertEqual(self.call("write", at=2000, snapshot=mark, recorded_only=True, **new),
                         "recorded")
        self.assertEqual(self.call(at=2001, **old), "unavailable")
        self.assertEqual(len(self.sent), 3 if warn_b else 2)
        self.assertEqual(self.call(at=2001, elapsed=True), "recorded 1001")
        notice = dict(key=(uid(9), *KEY[1:]), pending_for=KEY[0], review=True, revision=stamp)
        self.assertEqual(self.call(at=2001, **notice), "unavailable")
        return dict(new, repeat=True), notice

    def test_real_return_with_current_owner_has_its_own_notice_clock(self):
        route, notice = self.returned_review()
        for at, op in [(2100, "write"), (2520, "send")]:
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call(op, at=at, snapshot=self.ticket(KEY, **route),
                          error=delivery.SubmissionUncertain(), **route)
        self.assertEqual(self.call(at=2699, **notice), "unavailable")
        for who in (uid(7), uid(8)):
            self.assertEqual(self.call(at=2700, **dict(notice, key=(who, *KEY[1:]))), "unavailable")
        self.assertEqual(self.call(at=2700, **notice), "ready")
        self.assertEqual(self.call("send", at=2700, **notice), "deliver")
        self.assertEqual(self.call("send", at=2701, **notice), "recorded")
        self.assertEqual(self.call("send", at=2702, snapshot=self.ticket(KEY, **route), **route),
                         "deliver")
        self.assertEqual(self.call(at=3302, **notice), "unavailable")

    def test_local_busy_on_return_does_not_start_the_clock(self):
        from unittest.mock import patch
        route, notice = self.returned_review(first=delivery.SubmissionUncertain())
        with patch.object(delivery, "claim_chat", return_value=False):
            self.assertEqual(self.call("send", at=2100, snapshot=self.ticket(KEY, **route),
                                       **route), "busy")
        self.assertEqual(self.call(at=2700, **notice), "unavailable")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", at=2800, snapshot=self.ticket(KEY, **route),
                      error=delivery.SubmissionUncertain(), **route)
        self.assertEqual(self.call(at=3399, **notice), "unavailable")
        self.assertEqual(self.call(at=3400, **notice), "ready")

    def refused_return(self, op, delay, sender=None):
        route, notice = self.returned_review()
        stale = self.ticket(KEY, **route)
        refusal = delivery.NotSubmitted("busy")
        self.assertEqual(self.call(op, at=2100, snapshot=stale, error=refusal,
                                   sender=sender, **route), "busy yield" if sender else "busy")
        self.assertEqual(self.call(op, at=2101, snapshot=stale, **route), "unavailable")
        start = 2100 + delay
        self.assertEqual(self.call(at=start, **notice), "unavailable")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call(op, at=start, snapshot=self.ticket(KEY, **route),
                      error=delivery.SubmissionUncertain(), **route)
        # A definite refusal *after* this attempt must preserve its clock.
        self.assertEqual(self.call(op, at=start + 15, snapshot=self.ticket(KEY, **route),
                                   error=delivery.NotSubmitted("busy"), **route), "busy")
        self.assertEqual(self.call(at=start + 599, **notice), "unavailable")
        self.assertEqual(self.call(at=start + 600, **notice), "ready")
        self.assertEqual(self.call("send", at=start + 600, **notice), "deliver")
        self.assertEqual(self.call("send", at=start + 601, **notice), "recorded")

    def test_cloud_busy_before_first_return_does_not_consume_delay(self):
        self.refused_return("send", 60)

    def test_cloud_busy_yield_longer_than_delay_does_not_warn_immediately(self):
        self.refused_return("write", 615, sender=uid(9))

    def test_contended_route_cannot_forget_the_return_or_warn_early(self):
        from unittest.mock import patch
        route, notice = self.returned_review()
        with patch.object(delivery, "claim_route", return_value=False):
            self.assertEqual(self.call("write", at=2120, snapshot=self.ticket(KEY, **route),
                                       **route), "busy")
        self.assertEqual(self.call(at=2850, **notice), "unavailable")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("write", at=3000, snapshot=self.ticket(KEY, **route),
                      error=delivery.SubmissionUncertain(), **route)
        self.assertEqual(self.call(at=3599, **notice), "unavailable")
        self.assertEqual(self.call(at=3600, **notice), "ready")

    def edited_return(self, lock, op, observe=False, warn_b=False):
        from unittest.mock import patch
        route, notice = self.returned_review(warn_b=warn_b)
        old = self.ticket(KEY, **route)
        with patch.object(delivery, lock, return_value=False):
            self.assertEqual(self.call(op, at=2100, snapshot=old, **route), "busy")
        route["revision"] = notice["revision"] = "2025-09-10T08:13:00.000+03:00"
        self.assertEqual(self.call(op, at=2160, snapshot=old, **route), "unavailable")
        if observe:
            current = dict(route, repeat=False)
            kind, seen = self.call(at=2161, **current).split()
            self.assertEqual(kind, "recorded")
            self.assertEqual(self.call("write", at=2162, snapshot=seen,
                                       recorded_only=True, **current), "recorded")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call(op, at=2170, snapshot=self.ticket(KEY, **route),
                      error=delivery.SubmissionUncertain(), **route)
        self.assertEqual(self.call(at=2769, **notice), "unavailable")
        self.assertEqual(self.call(at=2770, **notice), "ready")
        self.assertEqual(self.call("send", at=2770, **notice), "deliver")
        self.assertEqual(self.call("send", at=2771, **notice), "recorded")
        self.assertEqual(len(self.sent), 5 if warn_b else 4)

    def test_previous_reviewer_notice_does_not_cover_a_return_after_busy(self):
        self.edited_return("claim_route", "send", warn_b=True)

    def test_prior_notice_does_not_cover_a_return_after_edit_and_observation(self):
        self.edited_return("claim_chat", "write", observe=True, warn_b=True)

    def test_notice_survives_an_edit_but_not_a_different_reviewer(self):
        owner = uid(9)
        who = (owner, *KEY[1:])
        for i, worker in enumerate((KEY[0], KEY[0], uid(6))):
            at = 1000 + 900 * i
            stamp = (REV, NEW_REV, "2025-09-10T08:19:00.000+03:00")[i]
            key = (worker, *KEY[1:])
            route = dict(review=True, owner=owner, revision=stamp, repeat=i == 1)
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("send", key, at=at, snapshot=self.ticket(key, **route),
                          error=delivery.SubmissionUncertain(), **route)
            notice = dict(review=True, pending_for=worker, revision=stamp)
            if i == 1:
                self.assertEqual(self.call("send", who, at+600, **notice), "recorded")
                continue
            self.assertEqual(self.call("send", who, at+599, **notice), "unavailable")
            self.assertEqual(self.call("send", who, at+600, **notice), "deliver")
            self.assertEqual(self.call("send", who, at+601, **notice), "recorded")
        self.assertEqual([t for t, _ in self.sent].count(owner), 2)

    def test_edited_return_after_chat_lock_starts_at_first_possible_write(self):
        self.edited_return("claim_chat", "write")

    def test_edited_return_after_route_lock_starts_at_first_possible_send(self):
        self.edited_return("claim_route", "send")

    def test_observing_new_stamp_after_local_busy_keeps_verified_return(self):
        self.edited_return("claim_chat", "write", observe=True)

    def test_return_must_match_the_observed_owner(self):
        route, notice = self.returned_review()
        route["owner"] = uid(10)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("write", at=2100, snapshot=self.ticket(KEY, **route),
                      error=delivery.SubmissionUncertain(), **route)
        for owner in (uid(7), uid(8), uid(9), uid(10)):
            other = dict(notice, key=(owner, *KEY[1:]))
            self.assertEqual(self.call(at=3000, **other), "unavailable")

    def test_accepted_return_does_not_warn_and_keeps_a_stale_draft_out(self):
        route, notice = self.returned_review()
        pending = self.ticket(KEY, **route)
        self.assertEqual(self.call("write", at=2100, snapshot=pending, **route), "deliver")
        self.assertEqual(self.call("send", at=2850, snapshot=pending, **route), "unavailable")
        self.assertEqual(self.call(at=3500, **notice), "unavailable")
        self.assertEqual(len(self.sent), 3)

    def test_return_before_another_assignment_never_warns_the_previous_owner(self):
        route, notice = self.returned_review()
        pending = self.ticket(KEY, **route)
        outsider = uid(11), *KEY[1:]
        third = dict(review=True, owner=uid(12), revision=route["revision"])
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", outsider, 2100, snapshot=self.ticket(outsider, **third),
                      error=delivery.SubmissionUncertain(), **third)
        self.assertEqual(self.call("write", at=2120, snapshot=pending, **route), "unavailable")
        self.assertEqual(self.call(at=2700, **notice), "unavailable")
        self.assertEqual(self.call(at=2700, **dict(notice, key=(uid(12), *KEY[1:]),
                                                  pending_for=uid(11))), "ready")

    def test_unbound_return_cannot_warn_a_later_owner(self):
        route, notice = self.returned_review(owner=None)
        route.pop("no_notice")
        route["owner"] = uid(9)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("write", at=2100, snapshot=self.ticket(KEY, **route),
                      error=delivery.SubmissionUncertain(), **route)
        self.assertEqual(self.call(at=3000, **notice), "unavailable")

    def test_interrupted_review_survives_busy_and_still_reaches_its_owner(self):
        worker, card, source = KEY
        owner = uid(9)
        route = dict(owner=owner, review=True, revision=REV)
        warning = dict(key=(owner, card, source), pending_for=worker, review=True, revision=REV)
        with self.assertRaises(delivery.StartedWithoutResult):
            self.call("write", snapshot=self.ticket(KEY, **route),
                      error=delivery.StartedWithoutResult(), **route)
        self.assertEqual(self.call("send", at=1005, snapshot=self.ticket(KEY, **route),
                                   error=delivery.NotSubmitted("busy"), **route), "busy")
        self.assertEqual(self.call(at=1599, **warning), "unavailable")
        self.assertEqual(self.call(at=1600, **warning), "ready")
        self.assertEqual(self.call("send", at=1602, snapshot=self.ticket(KEY, **route),
                                   **route), "deliver")
        self.assertEqual(self.call(at=1603, **warning), "unavailable")

    def test_retry_cannot_attach_a_return_address_to_an_unbound_review(self):
        owner = uid(9)
        for opts in (dict(no_notice=True), dict(owner=owner)):
            route = dict(review=True, revision=REV, **opts)
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("send", snapshot=self.ticket(KEY, **route),
                          error=delivery.SubmissionUncertain(), **route)
        self.assertEqual(self.call(key=(owner, *KEY[1:]), at=1600, review=True,
                                   pending_for=KEY[0], revision=REV), "unavailable")

    def test_same_reviewer_can_retry_while_the_owners_address_is_unavailable(self):
        owner = uid(8)
        before = dict(review=True, revision=REV, owner=owner)
        after = dict(review=True, revision=REV, no_notice=True)
        warning = dict(key=(owner, *KEY[1:]), pending_for=KEY[0], review=True, revision=REV)
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", snapshot=self.ticket(KEY, **before),
                      error=delivery.SubmissionUncertain(), **before)
        self.assertEqual(self.call("send", snapshot=self.ticket(KEY, **after), **after,
                                   error=delivery.NotSubmitted("busy")), "busy")
        self.assertEqual(self.call(at=1600, **warning), "ready")
        self.assertEqual(self.call("write", snapshot=self.ticket(KEY, **after), **after),
                         "deliver")
        self.assertEqual(self.call(at=1601, **warning), "unavailable")
        self.assertEqual(self.call("send", repeat=True, **after,
                                   snapshot=self.ticket(KEY, repeat=True, **after)), "deliver")

    def test_delayed_retry_cannot_follow_a_reassignment_without_a_notice_owner(self):
        worker, card, _ = KEY
        original = worker, card, card
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("write", original, error=delivery.SubmissionUncertain())
        self.assertEqual(self.call(key=original), "ready")
        self.assertEqual(self.call("send", (uid(8), card, card)), "deliver")
        for op in ("send", "write"):
            self.assertEqual(self.call(op, original), "unavailable")
        self.assertEqual(self.call(key=original, repeat=True), "unavailable")
        self.assertEqual(len(self.sent), 2)

    def test_fresh_read_after_an_edit_allows_the_same_work_but_no_stale_notice(self):
        worker, card, _ = KEY
        key = worker, card, card
        owner = uid(7)
        with self.assertRaises(delivery.StartedWithoutResult):
            self.call("write", key, error=delivery.StartedWithoutResult(), owner=owner, revision=REV)
        before_edit = self.ticket(key, assign=True, owner=owner, revision=REV)
        new = dict(assign=True, owner=owner, revision=NEW_REV)
        self.assertEqual(self.call("write", key, snapshot=before_edit, **new), "unavailable")
        self.assertEqual(self.call("send", key, snapshot=self.ticket(key, **new), **new), "deliver")
        self.assertEqual(self.call("send", key, snapshot=before_edit, assign=True,
                                   owner=owner, revision=REV), "unavailable")
        for stamp in (REV, NEW_REV):
            self.assertEqual(self.call(key=(owner, card, card), at=1600, pending_for=worker,
                                       revision=stamp), "unavailable")

    def test_busy_owner_taking_over_retires_the_older_assignment(self):
        worker, card, _ = KEY
        owner = uid(8)
        key, replacement = (worker, card, card), (owner, card, card)
        old = dict(owner=owner, revision=REV)
        with self.assertRaises(delivery.StartedWithoutResult):
            self.call("write", key, error=delivery.StartedWithoutResult(), **old)
        self.assertEqual(self.call(key=key, **old), "ready")
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("send", replacement, error=delivery.SubmissionUncertain())
        self.assertEqual(self.call("send", key, **old), "unavailable")
        self.assertEqual(self.call(key=replacement), "ready")
        self.assertEqual(self.call("write", replacement), "deliver")
        self.assertEqual([t for t, _ in self.sent], [worker, owner, owner])

    def test_access_refusal_does_not_enable_automatic_retry_or_skip_authorization(self):
        with self.assertRaises(PermissionError):
            self.call("write", error=PermissionError())
        self.assertEqual(self.call(outcome=True), "denied")
        self.assertEqual(self.call("send"), "unavailable")
        self.assertEqual(self.call("send", repeat=True, can_launch=lambda: False), "unavailable")
        self.assertEqual(self.call("send", repeat=True, can_launch=lambda: True), "deliver")
        self.assertEqual(len(self.sent), 2)

    def test_assignment_and_return_use_fresh_tickets_even_without_a_notice(self):
        for i, op in enumerate(("write", "send")):
            card = uid(220 + i)
            first = uid(8), card, card
            second = uid(5), card, card
            back = uid(8), card, uid(320 + i)
            def offer(key, **options):
                return self.call("send", key, snapshot=self.ticket(key, assign=True),
                                 assign=True, **options)
            self.assertEqual(offer(first), "deliver")
            with self.assertRaises(delivery.SubmissionUncertain):
                offer(second, error=delivery.SubmissionUncertain())
            token = self.ticket(second, assign=True)
            def during_draft():
                self.assertEqual(offer(back), "deliver")
                return self.note
            if op == "send":
                during_draft()
            self.assertEqual(action(CFG, self.state, op, second, 1001, assign=True,
                                    snapshot=token, interactive=True, read_note=during_draft,
                                    execute=self.fail), "unavailable")
            self.assertEqual(self.call(op, second, repeat=True), "unavailable")
            self.assertEqual(self.call(key=second, assign=True), "unavailable")
            self.assertEqual(self.call(key=back, assign=True), "recorded")
        self.assertEqual(len(self.sent), 6)

    def test_new_material_after_an_interruption_requires_a_fresh_assignment_check(self):
        # An older sender might not label a return with --assign. Ordinary
        # evidence can't choose a new worker or authorize a stale retry.
        for i, op in enumerate(("write", "send")):
            card = uid(400 + i)
            previous = uid(8), card, card
            current = uid(5), card, card
            self.assertEqual(self.call("send", previous), "deliver")
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("send", current, error=delivery.SubmissionUncertain())
            self.assertEqual(self.call(key=current), "ready")
            def meanwhile():
                self.assertEqual(self.call("send", (uid(8), card, uid(501))), "deliver")
                return self.note
            if op == "send":
                meanwhile()
            self.assertEqual(action(CFG, self.state, op, current, 1005, interactive=True,
                                    read_note=meanwhile, execute=self.fail), "unavailable")
            # If Craft still names the same worker the checked retry works.
            token = self.ticket(current, assign=True)
            self.assertEqual(self.call(op, current, assign=True, snapshot=token), "deliver")

    def test_assignment_ticket_does_not_cross_materials_modes_or_recipients(self):
        token = self.ticket(KEY, assign=True)
        for key in ((uid(8), *KEY[1:]), (*KEY[:2], uid(88)), (KEY[0], uid(85), KEY[2])):
            self.assertEqual(self.call("send", key, assign=True, snapshot=token), "unavailable")
        self.assertEqual(self.call("send", assign=True, snapshot=token, repeat=True), "unavailable")
        self.assertEqual(self.call("send", review=True, no_notice=True, revision=REV,
                                   snapshot=token), "unavailable")
        self.assertEqual(self.call("send", assign=True), "unavailable")
        self.assertEqual(self.call("write", assign=True, snapshot=token), "deliver")
        self.assertEqual(len(self.sent), 1)

    def test_restarted_result_store_recognizes_work_without_prompt_instructions(self):
        # Model the actual destination separately from both the relay and
        # Craft's result pointer. New receiver process for each delivery.
        # Nothing can be deduplicated by an in-memory "seen" set.
        recipient = """
from pathlib import Path
import os,sys
root,card,version,stop = sys.argv[1:]
result = Path(root) / (card + '.' + version)
pointer = Path(root) / 'link'
if not result.exists():
    with open(Path(root) / 'effects', 'a') as effects:
        effects.write('performed ')
    result.write_text('done')
    if stop == 'after':
        os._exit(7)
if result.read_text() == 'done':
    pointer.write_text(result.name)
"""
        def process(body, stop="no"):
            self.assertNotRegex(body.casefold(), "проверь сам результат|повтор|запись|при сомнении")
            source, case = re.findall(r"&blockId=([a-f0-9-]+)", body)
            return subprocess.run([sys.executable, "-IB", "-c", recipient,
                                   str(dest), case, source, stop], timeout=5).returncode
        with TemporaryDirectory() as folder:
            dest = Path(folder)
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("write", error=delivery.SubmissionUncertain())
            self.assertEqual(process(self.sent[0][1], "after"), 7)
            self.assertFalse((dest / "link").exists())
            self.assertEqual(self.call("send"), "deliver")
            self.assertEqual(process(self.sent[1][1]), 0)
            self.assertEqual(self.call("write", repeat=True), "deliver")
            self.assertEqual(process(self.sent[2][1]), 0)
            self.assertEqual((dest / "effects").read_text(), "performed ")
            self.assertEqual((dest / "link").read_text(), KEY[1] + "." + KEY[2])
            self.assertEqual(self.call("send", (*KEY[:2], uid(660))), "deliver")
            self.assertEqual(process(self.sent[3][1]), 0)
            self.assertEqual((dest / "effects").read_text(), "performed performed ")

    def test_reassign_during_a_busy_launch_fences_unfinished_retries(self):
        for i, reason in enumerate((delivery.NotSubmitted("busy"), FileNotFoundError())):
            card = uid(780 + i)
            first, back = (uid(8), card, card), (uid(9), card, uid(44))
            with self.assertRaises(delivery.StartedWithoutResult):
                self.call("write", first, error=delivery.StartedWithoutResult())
            token = self.ticket(first, assign=True)
            new = self.ticket(back, assign=True)
            if i == 0:
                self.assertEqual(self.call("send", back, assign=True, snapshot=new,
                                           error=reason), "busy")
            else:
                with self.assertRaises(FileNotFoundError):
                    self.call("send", back, assign=True, snapshot=new, error=reason)
            self.assertEqual(self.call("write", first, assign=True, snapshot=token), "unavailable")
            self.assertEqual(self.call("send", first), "unavailable")
            self.assertEqual(self.call("write", back, assign=True,
                                       snapshot=self.ticket(back, assign=True)), "deliver")

    def test_no_assignment_can_replace_a_desk_question_or_owner_warning(self):
        cfg = dict(CFG, inbox=uid(61), intake=uid(5), workguide=uid(62),
                   staff=uid(63), hr=uid(7))
        for key, extra in ((KEY, dict(review=True, revision=REV, no_notice=True)),
                           (KEY, dict(question=True)), (KEY, dict(pending_for=uid(6))),
                           ((uid(5), uid(61), uid(74)), {}), ((uid(7), uid(63), uid(90)), {})):
            with self.assertRaises(ValueError):
                action(cfg, self.state, "status", key, 1000, interactive=False,
                       execute=self.fail, assign=True, **extra)

    def test_upgrading_a_legacy_interruption_does_not_lose_a_warning_or_revive_old_work(self):
        worker, card, _ = KEY
        owner = uid(7)
        first = worker, card, card
        self.call()
        with sqlite3.connect(self.state / "handover.sqlite") as db:
            db.execute("INSERT INTO handover VALUES(?,?,?,?,NULL,0)", (*first, 1000))
            db.execute("INSERT INTO notice_target VALUES(?,?,?,?)", (card, worker, owner, REV))
        notice = dict(key=(owner, card, card), pending_for=worker, revision=REV, at=1600)
        self.assertEqual(self.call(**notice), "ready")
        self.assertEqual(self.call("send", first, 1005, owner=owner, revision=REV,
                                   error=delivery.NotSubmitted("busy")), "busy")
        self.assertEqual(self.call(**notice), "ready")
        with sqlite3.connect(self.state / "handover.sqlite") as db:
            db.execute("DROP TABLE worker_route")  # repeat the upgrade before reassignment
        self.assertEqual(self.call("send", (owner, card, card)), "deliver")
        self.assertEqual(self.call(**notice), "unavailable")
        self.assertEqual(self.call("write", first, 1610), "unavailable")
        self.assertEqual(self.call(key=first, assign=True, repeat=True), "unavailable")

    def test_work_item_stays_fenced_from_reservation_to_admission(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        for i, kind in enumerate(("assign", "return", "review")):
            c, s = uid(910+i), uid(920+i)
            a, b = uid(5), uid(6)
            old = (a,c,s if kind == "review" else c)
            new = (b,c,c if kind == "assign" else s)
            before = (dict(review=True, revision=REV, owner=uid(8)) if kind == "review"
                      else dict(assign=True))
            after = (dict(review=True, revision=NEW_REV, owner=uid(8)) if kind == "review"
                     else dict(assign=True))
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("send", old, snapshot=self.ticket(old, **before),
                          error=delivery.SubmissionUncertain(), **before)
            held, release = Event(), Event()
            def admit(*_):
                held.set()
                self.assertTrue(release.wait(8))
                return "accepted"
            with ThreadPoolExecutor(max_workers=1) as pool:
                delayed = pool.submit(action, CFG, self.state, "write", old, 1005,
                                      interactive=True, execute=admit, read_note=lambda:self.note,
                                      snapshot=self.ticket(old, **before), **before)
                try:
                    self.assertTrue(held.wait(8))
                    for op in ("send","write"):
                        token = self.ticket(new, **after)
                        self.assertEqual(self.call(op, new, snapshot=token, **after), "busy")
                        # A checked change invalidates even its own stale
                        # snapshot. Both transports must re-read the card.
                        self.assertEqual(self.call(op, new, snapshot=token, **after), "unavailable")
                    self.assertEqual(self.call(key=new, outcome=True), "ready")
                    self.assertEqual(self.call("send", (b,uid(930+i),uid(930+i))), "deliver")
                finally:
                    release.set()
                self.assertEqual(delayed.result(timeout=8), "deliver")
            self.assertEqual(self.call("write", new, snapshot=self.ticket(new, **after),
                                       **after), "deliver")
            self.assertEqual(self.call(key=old, outcome=True), "accepted")

    def test_edited_review_keeps_original_warning_until_delivery(self):
        from itertools import product
        cases = product(("write", "send"), ("write", "send"),
                        (delivery.NotSubmitted, delivery.SubmissionUncertain,
                         delivery.StartedWithoutResult))
        for i, (first, second, error) in enumerate(cases):
            with self.subTest(first=first, second=second, error=error):
                worker, owner, card, source = uid(5), uid(7), uid(1700+i), uid(2000+i)
                task, notice = (worker, card, source), (owner, card, source)
                route = dict(review=True, owner=owner, revision=REV)
                warning = dict(review=True, pending_for=worker, revision=NEW_REV)
                with self.assertRaises(delivery.SubmissionUncertain):
                    self.call(first, task, snapshot=self.ticket(task, **route),
                              error=delivery.SubmissionUncertain(), **route)
                edited = dict(route, revision=NEW_REV, repeat=True)
                ticket = self.ticket(task, **edited)
                def resend():
                    return self.call(second, task, 1020, snapshot=ticket, error=error("busy"),
                                     **edited)
                if error is delivery.NotSubmitted:
                    self.assertEqual(resend(), "busy")
                else:
                    with self.assertRaises(error):
                        resend()
                self.assertEqual(self.call(key=notice, at=1599, **warning), "unavailable")
                self.assertEqual(self.call(key=notice, at=1600, **dict(warning, revision=REV)),
                                 "unavailable")
                self.assertEqual(self.call(key=notice, at=1600, **warning), "ready")
                self.assertEqual(self.call("send", notice, 1610, **warning), "deliver")
                self.assertEqual(self.call("send", notice, 1620, **warning), "recorded")
                self.assertEqual(self.call("send", task, 1630, **edited,
                                           snapshot=self.ticket(task, **edited)), "deliver")
                self.assertEqual(self.call(key=notice, at=1640, **warning), "unavailable")

    def test_fresh_stamp_for_same_material_retries_without_fake_reassignment(self):
        for i, op in enumerate(("send", "write")):
            key = KEY[0], uid(950+i), KEY[2]
            original = dict(review=True, revision=REV, owner=uid(8))
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call(op, key, snapshot=self.ticket(key, **original),
                          error=delivery.SubmissionUncertain(), **original)
            stale = self.ticket(key, **original)
            edited = dict(original, revision=NEW_REV, repeat=True)
            self.assertEqual(self.call(op,key,snapshot=self.ticket(key, **edited), **edited),
                             "deliver")
            self.assertEqual(self.call(op,key,snapshot=stale, **original),"unavailable")
            self.assertEqual(self.call(key=(uid(8),*key[1:]), at=1700, review=True,
                                       pending_for=key[0], revision=REV), "unavailable")

    def test_edited_review_does_not_move_or_create_a_warning(self):
        for i, change in enumerate(("worker", "owner", "result", "missing", "unknown")):
            with self.subTest(change=change):
                worker, owner, card, source = uid(5), uid(7), uid(2300+i), uid(2400+i)
                prior = worker, card, source
                before = dict(review=True, revision=REV)
                before.update(dict(no_notice=True) if change == "missing" else dict(owner=owner))
                with self.assertRaises(delivery.SubmissionUncertain):
                    self.call("send", prior, snapshot=self.ticket(prior, **before),
                              error=delivery.SubmissionUncertain(), **before)
                new = (uid(6) if change == "worker" else worker, card,
                       uid(2420+i) if change == "result" else source)
                now_owner = uid(8) if change == "owner" else owner
                after = dict(review=True, revision=NEW_REV, repeat=True)
                after.update(dict(no_notice=True) if change == "unknown" else dict(owner=now_owner))
                token = self.ticket(new, **after)
                self.assertEqual(self.call("write", new, 1020, snapshot=token,
                                           error=delivery.NotSubmitted("busy"), **after), "busy")
                self.assertEqual(self.call(key=(owner, card, source), at=1700, pending_for=worker,
                                           revision=REV, review=True), "unavailable")
                for contact in (owner, now_owner):
                    self.assertEqual(self.call(key=(contact, card, new[2]), at=1700,
                                               pending_for=new[0], revision=NEW_REV, review=True),
                                     "unavailable")

    def test_delayed_material_retry_cannot_overtake_a_new_recipient(self):
        for i, mode in enumerate(("owner", "assignment", "review")):
            card, source = uid(970+i), uid(980+i)
            old, new = (uid(5), card, source), (uid(6), card, source)
            with self.assertRaises(delivery.SubmissionUncertain):
                self.call("write", old, error=delivery.SubmissionUncertain())
            self.assertEqual(self.call(key=old), "ready")
            def change():
                args = {} if mode == "owner" else (dict(assign=True) if mode == "assignment"
                        else dict(review=True, no_notice=True, revision=REV))
                if args:
                    args["snapshot"] = self.ticket(new, **args)
                self.assertEqual(self.call("send", new, **args), "deliver")
                return self.note
            self.assertEqual(action(CFG, self.state, "write", old, 1005, interactive=True,
                                    read_note=change, execute=self.fail), "unavailable")
            self.assertEqual(self.call("send", old), "unavailable")
            self.assertEqual(self.call("send", old, repeat=True), "unavailable")
            self.assertEqual(self.call(key=new, outcome=True), "accepted")
            # An advisory message that is still relevant needs a new
            # status and Craft re-read. It cannot reassign the work.
            self.assertEqual(self.call("write", old, snapshot=self.ticket(old)), "deliver")
            self.assertEqual(self.call(key=new, outcome=True), "accepted")

    def test_relay_contention_never_tells_a_single_sender_to_end_the_turn(self):
        from contextlib import ExitStack

        target, sender = uid(5), uid(8)
        for i, mode in enumerate(("initial", "return", "review")):
            for j, lock in enumerate(("card", "chat")):
                with self.subTest(route=mode, lock=lock):
                    card = uid(1200 + 2 * i + j)
                    key = target, card, card if mode == "initial" else uid(1400 + 2 * i + j)
                    flags = dict(assign=True) if mode != "review" else dict(
                        review=True, owner=sender, revision=REV)
                    count = len(self.sent)
                    with ExitStack() as guard:
                        if lock == "chat":
                            self.assertTrue(delivery.claim_chat(guard, self.state, target))
                        else:
                            self.assertTrue(delivery.claim_route(
                                guard, self.state, card, exclusive=True))
                        for _ in range(2):
                            ticket = self.ticket(key, sender=sender, **flags)
                            self.assertEqual(self.call("write", key, snapshot=ticket,
                                                       sender=sender, **flags), "busy")
                        self.assertEqual(len(self.sent), count)
                        self.assertEqual(self.call(key=key, outcome=True), "ready")
                    ticket = self.ticket(key, sender=sender, **flags)
                    self.assertEqual(self.call("write", key, snapshot=ticket,
                                               sender=sender, **flags), "deliver")
                    self.assertEqual(len(self.sent), count + 1)
                    self.assertEqual(self.sent[-1][0], target)

    def test_status_during_another_retry_has_no_remote_busy_evidence(self):
        from contextlib import ExitStack

        route = dict(assign=True, sender=uid(7))
        with self.assertRaises(delivery.SubmissionUncertain):
            self.call("write", snapshot=self.ticket(KEY, **route),
                      error=delivery.SubmissionUncertain(), **route)
        with ExitStack() as guard:
            self.assertTrue(delivery.claim_chat(guard, self.state, KEY[0]))
            self.assertEqual(self.call(**route), "busy")
        ticket = self.ticket(KEY, **route)
        self.assertEqual(self.call("write", snapshot=ticket, **route), "deliver")

    def test_crossed_calls_have_opposite_busy_advice_and_both_can_continue(self):
        a, b = uid(5), uid(6)
        work = {a: (b, uid(540), uid(540)), b: (a, uid(541), uid(542))}
        active = {a, b}
        received = []
        def send(sender):
            key = work[sender]
            target, card, source = key
            rules = (dict(assign=True) if card == source
                     else dict(review=True, revision=REV, no_notice=True))
            def post(t, body):
                if t in active:
                    raise delivery.NotSubmitted("busy")
                self.assertNotIn(sender, body)
                self.assertIn(card, body)
                self.assertIn(source, body)
                active.add(t)
                received.append(t)
                return "accepted"
            return action(CFG, self.state, "write", key, 1000, interactive=True,
                          execute=post, read_note=lambda: self.note, sender=sender,
                          snapshot=self.ticket(key, **rules), **rules)
        for _ in range(2):
            self.assertEqual(send(a), "busy")
            self.assertEqual(send(b), "busy yield")
        # Both requests are visible in their original board items. B
        # finishes its own turn. A's retry starts B immediately.
        active.remove(b)
        self.assertEqual(send(a), "deliver")
        active.remove(a)
        self.assertEqual(send(b), "deliver")
        self.assertEqual(received, [b, a])
        for key in work.values():
            self.assertEqual(self.call(key=key, outcome=True), "accepted")

    def test_busy_hint_does_not_grant_identity_or_apply_to_backup(self):
        for sender in (uid(99), KEY[0], "name"):
            with self.assertRaises(ValueError):
                self.call("write", assign=True, sender=sender)
        with self.assertRaises(ValueError):
            self.call("send", assign=True, sender=uid(6))
        self.assertEqual(self.sent, [])
