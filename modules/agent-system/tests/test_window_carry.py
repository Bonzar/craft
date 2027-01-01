"""Amend an announced weekly reset after the next real window has opened."""
from contextlib import closing
from fractions import Fraction
from itertools import product
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from window_example import Board, T, delivery, item, reading, weekly
from lib.channel import window_budget as budget

ROUTES = ("send", "write", "scheduled")


class Chain:
    """One real temporary database, synthetic jobs and two explicit layouts."""
    def __init__(self, path, route, single, deadline):
        self.path, self.route = path, route
        self.single, self.deadline = single, deadline
        self.spent = 0

    def pair(self, short, long):
        return (long,) if self.single else (short, long)

    def job(self, i, cost=100):
        return item(i, cost=self.pair(150, cost))

    def frame(self, t, n, *, amend=None):
        data = {}
        if self.deadline and (not t or amend is not None):
            new = T+self.deadline if amend is None else amend
            data.update(announced=self.pair(0, new), verified=self.pair(False, True),
                        event=self.pair("", "E"))
            if amend is not None:
                data["replaces"] = self.pair(0, T+self.deadline)
        left = self.pair(5000-150*n, 6000-self.spent)
        return (weekly if self.single else reading)(T+t, remaining=left, **data)

    def seed(self, test, n, actual=100):
        for i in range(n):
            b = Board(self.path, T+600*i)
            b.add(self.job(i))
            first, = b.runner().signal(self.route, self.frame(600*i, i))
            test.assertEqual(first.status, "started")
            b.time += 240
            b.finish(self.job(i), self.pair(150, actual))
            self.spent += actual

    def inspect(self):
        with Board(self.path).runner().transaction() as db:
            st = budget.read(db)
            w = st["window"]
            rows = db.execute("SELECT cycle,long,settled FROM budget_step ORDER BY cycle,card")
            return (st["cycle"], w["carry"][-1], w["budget"][-1]), rows.fetchall()


class TestCarry(unittest.TestCase):
    def exercise(self, c, n, mode, new=0, gate="ready"):
        c.seed(self, n)
        t = 600*n
        b = Board(c.path, T+t)
        b.add(c.job(n))
        b.mode = mode
        before, = b.runner().signal(c.route, c.frame(t, n))
        self.assertEqual(before.status, dict(busy="busy", normal="started", lost="unknown")[mode])
        pot, initial = c.inspect()
        self.assertEqual(pot[:2], (n+1, {3000: 860*n, 1200: 2300, 0: 0}[c.deadline]))
        self.assertEqual(len(initial), n + (mode != "busy"))
        for i in (n+1, n+2):
            b.add(c.job(i))

        # A fresh process can first observe the change with no work or no seats.
        b = Board(c.path, T+t+1, only=c.job(9).card if gate == "empty" else None)
        frame = c.frame(t+1, n, amend=new)
        decisions = b.runner(seats=0 if gate == "full" else 3).signal(c.route, frame)
        corrected = (n+1, 6, 112) if new else (n+1, 0, 100)
        if gate != "ready":
            expected = [] if gate == "empty" else ["no-seat"]*3
            self.assertEqual([x.status for x in decisions], expected)
            self.assertEqual(c.inspect(), (corrected, initial))
            b = Board(c.path, T+t+2)
            frame = c.frame(t+2, n)
            decisions = b.runner().signal(c.route, frame)
        self.assertEqual(sum(d.status == "started" for d in decisions), int(mode == "busy"))
        self.assertEqual([d.status for d in decisions[1:]], ["window", "window"])
        pot, actual = c.inspect()
        self.assertEqual(pot, corrected)
        self.assertEqual(actual, [(i+1, 100, T+i*600+240) for i in range(n)] +
                         [(n+1, 100, None)])
        # Count independent board effects too. A lost acknowledgement is not a refund.
        again = Board(c.path, b.time)
        replay = again.runner().signal("write" if c.route == "send" else "send", frame)
        self.assertFalse(any(d.grant for d in replay))
        self.assertEqual(c.inspect(), (pot, actual))
        self.assertEqual([len(again.get(c.job(i).card)["starts"]) for i in range(n+3)],
                         [1]*(n+1) + [0, 0])

    def test_one_two_three_windows_vs_unannounced_control(self):
        for n, single, route in product((1, 2, 3), (False, True), ROUTES):
            for deadline, mode in ((0, "busy"), (3000, "busy"), (3000, "normal"), (3000, "lost")):
                with self.subTest(n=n, single=single, route=route, deadline=deadline, mode=mode), \
                        tempfile.TemporaryDirectory() as path:
                    self.exercise(Chain(path, route, single, deadline), n, mode)

    def test_open_window_cancel_and_shift_without_immediate_start(self):
        for single, route, new in product((False, True), ROUTES, (0, T+27000)):
            for mode, gate in (("busy", "ready"), ("busy", "empty"), ("busy", "full"),
                               ("normal", "ready")):
                with self.subTest(single=single, route=route, new=new, mode=mode, gate=gate), \
                        tempfile.TemporaryDirectory() as path:
                    self.exercise(Chain(path, route, single, 1200), 1, mode, new, gate)

    def test_variable_charges_against_fractional_reference(self):
        # 336 distinct chains. Independent arithmetic, using actual costs
        # of completed steps, followed by one live reservation.
        for n in (1, 2, 3):
            for actual, single, target in product(product((0, 80, 100, 120), repeat=n),
                                                  (False, True), (0, 27000)):
                with self.subTest(actual=actual, single=single, target=target), \
                        closing(sqlite3.connect(":memory:")) as db:
                    c = Chain(None, "scheduled", single, 3000)
                    budget.init(db)
                    u = 0
                    for i in range(n+1):
                        t = 600*i
                        frame = c.frame(t, i)
                        self.assertIsNone(budget.observe(db, T+t, frame))
                        grant = budget.reserve(db, T+t, c.job(i), 600, 3, 0)
                        self.assertEqual(grant.end, T+t+600)
                        # Reconstruct the chain without using the adapter's
                        # carry, budget, or rounding functions.
                        share = Fraction(600, (target or 28800) - t)
                        cap = int(u + (4800 - c.spent - u) * share)
                        if i < n:
                            db.execute("UPDATE budget_step SET long=?, settled=? WHERE cycle=?",
                                       (actual[i], T+t+240, i+1))
                            u = max(0, cap - actual[i])
                            c.spent += actual[i]
                    update = c.frame(t+1, n, amend=T+target if target else 0)
                    self.assertIsNone(budget.observe(db, T+t+1, update))
                    w = budget.read(db)["window"]
                    self.assertEqual((w["carry"][-1], w["budget"][-1]), (u, cap))
                    self.assertEqual(db.execute("SELECT SUM(long) FROM budget_step").fetchone(),
                                     (sum(actual)+100,))

    def test_exact_surplus_after_a_step_already_started(self):
        # Actual 80 replaces estimate 100 per closed window. In the new window
        # 100 has already been accepted. Try one unit too much, then exact fit.
        for n, single in product((1, 2, 3), (False, True)):
            with self.subTest(n=n, single=single), tempfile.TemporaryDirectory() as path:
                c = Chain(path, "write", single, 3000)
                c.seed(self, n, actual=80)
                b = Board(path, T+600*n)
                b.add(c.job(n))
                self.assertEqual(b.runner().signal(c.route, c.frame(600*n, n))[0].status, "started")
                u = 20*n
                b.add(c.job(n+1, u+1))
                b.add(c.job(n+2, u))
                b = Board(path, T+600*n+1)
                frame = c.frame(600*n+1, n, amend=0)
                decisions = b.runner().signal("send", frame)
                self.assertEqual([x.status for x in decisions], ["unknown", "window", "started"])
                self.assertEqual(decisions[-1].grant.left[-1], 0)
                self.assertFalse(any(d.grant for d in b.runner().signal("scheduled", frame)))
                pot, rows = c.inspect()
                self.assertEqual(pot, (n+1, u, 100+u))
                self.assertEqual([r[1] for r in rows], [80]*n + [100, u])
                self.assertEqual([len(b.get(c.job(i).card)["starts"]) for i in range(n, n+3)],
                                 [1, 0, 1])

    def test_late_proof_reduces_the_repriced_carry(self):
        with tempfile.TemporaryDirectory() as path:
            c = Chain(path, "scheduled", True, 1200)
            b = Board(path)
            a = c.job(0, 80)
            b.add(a)
            b.mode = "lost"
            self.assertEqual(b.runner().signal(c.route, c.frame(0, 0))[0].status, "unknown")
            b = Board(path, T+600, only=c.job(1).card)
            b.add(c.job(1))
            b.mode = "busy"
            self.assertEqual(b.runner().signal(c.route, c.frame(600, 0))[0].status, "busy")
            b = Board(path, T+601, only=c.job(9).card)
            self.assertEqual(b.runner().signal(c.route, c.frame(601, 0, amend=0)), [])
            self.assertEqual(c.inspect()[0], (2, 20, 120))
            b.time += 1
            b.finish(a, (100,))
            c.spent = 100
            self.assertEqual(b.runner().signal(c.route, c.frame(602, 1)), [])
            self.assertEqual(c.inspect(), ((2, 0, 100), [(1, 100, T+602)]))
            b = Board(path, T+603)
            b.add(c.job(2, 1))
            self.assertEqual([d.status for d in b.runner().signal("write", c.frame(603, 1))],
                             ["started", "window"])

    def test_late_overrun_and_original_meter_watermark(self):
        for covered in (False, True):
            with self.subTest(covered=covered), tempfile.TemporaryDirectory() as path:
                c = Chain(path, "scheduled", True, 3000)
                b = Board(path)
                a, other = c.job(0), c.job(1, 80)
                b.add(a)
                b.mode = "lost"
                self.assertEqual(b.runner().signal(c.route, c.frame(0, 0))[0].status, "unknown")
                if covered:
                    b.time = T+240
                    b.finish(a, (200,))
                    c.spent = 200
                # A local proof is still missing, even if the meter already
                # includes the actual 200. Only the estimate 100 was reserved.
                b = Board(path, T+600, only=other.card)
                b.add(other)
                fact = b.fact

                def delayed(key):
                    return "unknown" if key == a.key else fact(key)

                with patch.object(b, "fact", delayed):
                    self.assertEqual(b.runner().signal(c.route, c.frame(600, 0))[0].status, "started")
                    b.time += 240
                    b.finish(other)
                    c.spent += 80
                    b.time, b.only, b.mode = T+1200, c.job(2).card, "busy"
                    # Meter already includes 200 -> preserve the lower bound
                    # 4500. Otherwise reduce the former 4700 to 4600, once.
                    base = 4500 if covered else 4600
                    u = base // 47 - 80
                    cap = u + (base - 80 - u) // 46
                    b.add(c.job(2, cap+1))
                    self.assertEqual(b.runner().signal(c.route, c.frame(1200, 0))[0].status, "busy")
                b = Board(path, T+1201)
                if not covered:
                    b.finish(a, (200,))
                    c.spent += 200
                b.add(c.job(3, cap))
                update = c.frame(1201, 0, amend=0)
                self.assertEqual([x.status for x in b.runner().signal("send", update)],
                                 ["window", "started"])
                self.assertFalse(any(d.grant for d in b.runner().signal("write", update)))
                pot, rows = c.inspect()
                self.assertEqual(pot, (3, u, cap))
                self.assertEqual([r[1] for r in rows], [200, 80, cap])

    def test_prior_acceptances_above_new_limit_stay_charged(self):
        for n in (1, 2, 3):
            with self.subTest(n=n), tempfile.TemporaryDirectory() as path:
                c = Chain(path, "scheduled", True, 3000)
                c.seed(self, n)
                t = 600*n
                b = Board(path, T+t)
                b.add(c.job(n))
                b.add(c.job(n+1))
                self.assertEqual([d.status for d in b.runner().signal(c.route, c.frame(t, n))],
                                 ["started", "started"])
                b.time += 240
                b.finish(c.job(n))
                c.spent += 100
                b.add(c.job(n+2, 1))
                update = c.frame(t+240, n, amend=0)
                self.assertEqual([d.status for d in b.runner().signal("send", update)],
                                 ["unknown", "window"])
                pot, rows = c.inspect()
                self.assertEqual(pot, (n+1, 0, 100))
                self.assertEqual(rows[-2:], [(n+1, 100, b.time), (n+1, 100, None)])
                self.assertEqual(len(rows), n+2)
                self.assertFalse(any(d.grant for d in b.runner().signal("write", update)))
                self.assertEqual(c.inspect(), (pot, rows))

    def test_amendment_between_reservation_and_acceptance(self):
        for route, held in product(("write", "send"), ("normal", "lost", "busy")):
            with self.subTest(route=route, held=held), tempfile.TemporaryDirectory() as path:
                c = Chain(path, route, True, 3000)
                c.seed(self, 3)
                b = Board(path, T+1800)
                b.add(c.job(3))
                b.mode = held
                b.runner().signal(route, c.frame(1800, 3))
                b = Board(path, T+1801, only=c.job(4).card)
                b.add(c.job(4))
                r, launch = b.runner(), delivery.launch

                def amend(*args):
                    b.time += 1
                    with r.transaction() as db:
                        self.assertIsNone(budget.observe(db, b.time, c.frame(1802, 3, amend=0)))
                    self.assertEqual(c.inspect()[0], (4, 0, 100))
                    return launch(*args)

                with patch.object(delivery, "launch", amend):
                    attempt, = r.signal(route, c.frame(1801, 3))
                free = held == "busy"
                self.assertEqual(attempt.status, "started" if free else "meter-changed")
                self.assertEqual(len(b.get(c.job(4).card)["starts"]), int(free))
                self.assertEqual(len(b.get(c.job(3).card)["starts"]), int(not free))
                self.assertEqual(c.inspect()[1][-1], (4, 100, None))
                self.assertEqual(len(c.inspect()[1]), 4)
                b = Board(path, T+1803)
                retry = b.runner().signal("scheduled", c.frame(1803, 3))
                self.assertFalse(any(d.grant for d in retry))

    def test_repeated_shift_cannot_enlarge_closed_pots(self):
        with tempfile.TemporaryDirectory() as path:
            c = Chain(path, "scheduled", True, 3000)
            c.seed(self, 3)
            b = Board(path, T+1800)
            b.add(c.job(3))
            b.mode = "busy"
            self.assertEqual(b.runner().signal(c.route, c.frame(1800, 3))[0].status, "busy")
            for t, new, u in ((1801, 27000, 18), (1802, 2400, 18), (1803, 0, 0)):
                b = Board(path, T+t, only=c.job(9).card)
                update = c.frame(t, 3, amend=T+new if new else 0)
                self.assertEqual(b.runner().signal(c.route, update), [])
                self.assertEqual(c.inspect()[0][1], u)
                c.deadline = new
            self.assertEqual(c.inspect()[0], (4, 0, 100))


if __name__ == "__main__":
    unittest.main()
