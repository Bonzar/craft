"""Synthetic, local-only regression suite for the standalone window calculation."""
import ast
from fractions import Fraction
from itertools import product
import json
from pathlib import Path
import random
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "lib" / "budget.py"
EXAMPLE = Path(__file__).with_name("budget_example.json")
LATE = Path(__file__).with_name("budget_late.json")
sys.path.insert(0, str(SCRIPT.parent))
from budget import Hold, Meter, calculate, plan, upper


def frame(now, spent=0, short=0, *, single=False, **changes):
    def pair(a, b):
        return [b] if single else [a, b]
    data = dict(measured=now, limits=["weekly"] if single else ["short", "weekly"],
                remaining=pair(5000-short, 6000-spent), resets=pair(7200, 28800),
                through=pair(now, now), error=pair(100, 100), external=pair(200, 200),
                rate=pair(100, 50), lag=120, max_age=90,
                interactive=pair(600, 500), personal=pair(300, 300), allowed=True)
    data.update(changes)
    return data


def event(at, before=0, single=False):
    return dict(announced=[at] if single else [0, at],
                replaces=[before] if single else [0, before],
                event=["A"] if single else ["", "A"],
                verified=[True] if single else [False, True])


def ask(step, long=100, single=False):
    return dict(step=step, cost=[long] if single else [150, long], seconds=240)


def fact(step, state, *, ticket=None, **extra):
    return dict(ticket=step if ticket is None else ticket, step=step, state=state, **extra)


def settled(step, finished, long=100, single=False, *, ticket=None):
    return fact(step, "settled", ticket=ticket, finished=finished,
                actual=[long] if single else [150, long])


def late_cost(single=True, moved=False, fresh=False):
    """Late cost in the final estimate. No intervening recomputation or service."""
    def sample(t, spent=0, short=0, **kwargs):
        return frame(t, spent, short, single=single, **kwargs)
    def job(step, price):
        return ask(step, price, single)
    through = [1200] if single else [1200, 1200]
    trace = [
        dict(now=0, meter=sample(0, **event(3000, single=single)), requests=[job(1, 100)]),
        dict(now=600, meter=sample(600), facts=[fact(1, "unknown")],
             requests=[job(2, 80)]),
        dict(now=840, meter=sample(840, 80, 150), facts=[settled(2, 840, 80, single)]),
        dict(now=1200, meter=sample(1200, 80, 150), requests=[job(3, 115)]),
        dict(now=1201, meter=sample(1201, 80, 150, through=through,
                                      **({} if moved else event(0, 3000, single))),
             facts=[fact(3, "refused")]),
        dict(now=1202, permission=True, preview=True, requests=[job(4, 115)]),
    ]
    if moved:
        trace.append(dict(now=1202, meter=sample(1202, 80, 150, through=through,
                                                 **event(0, 3000, single))))
    last = dict(now=1203, facts=[settled(1, 1203, 200, single)], preview=True,
                requests=[job(4, 115), job(5, 114)])
    if fresh:
        last['meter'] = sample(1203, 80, 150, through=through)
    else:
        last['permission'] = True
    trace.append(last)
    return trace


def signals(actual, single=False, at=3000, target=0, prior="refused"):
    events = []
    n = len(actual)
    for k in range(n+1):
        now = k*600
        notice = event(at, single=single) if not k and at else {}
        meter = frame(now, sum(actual[:k]), k*150, single=single, **notice)
        facts = [settled(k, now-360, actual[k-1], single)] if k else []
        events.append(dict(now=now, meter=meter, facts=facts,
                           requests=[ask(k+1, single=single)]))
    now = n*600+1
    change = event(target, at, single) if at else {}
    meter = frame(now, sum(actual), n*150, single=single, **change)
    events.append(dict(now=now, meter=meter,
                       facts=[] if prior == "reserved" else [fact(n+1, prior)],
                       requests=[ask(j, single=single) for j in range(n+1, n+4)]))
    return events


def run(events, seats=3):
    return calculate(tick=600, seats=seats, events=events)


def statuses(out):
    return [d["status"] for d in out["decisions"]]


def reference(actual, target):
    """Independent arithmetic using fractions and the supplied final costs."""
    carry = 0
    for k in range(len(actual)+1):
        net = 4800 - sum(actual[:k])
        share = Fraction(600, (target or 28800) - k*600)
        cap = int(carry + (net-carry)*share)
        if k < len(actual):
            carry = max(0, cap - actual[k])
    return carry, cap


class TestWindow(unittest.TestCase):
    def test_reference_and_rounding(self):
        m = Meter(**frame(0))
        self.assertEqual(m.net(0, (0, 0)), (3600, 4800))
        self.assertEqual(m.net(1, (0, 0)), (3598, 4799))
        self.assertEqual(plan((3600, 4800), (7200, 28800), (0, 0), (150, 100), 240, 600),
                         (600, (0, 0), (300, 100)))
        self.assertEqual(upper("1.50001"), 151)
        self.assertEqual(upper("0.001"), 1)
        with self.assertRaises(Hold):
            plan((100,), (239,), (0,), (100,), 240, 600)

    def test_control_and_cancel_after_one_to_seven_windows(self):
        for n, single, at in product(range(1, 8), (False, True), (0, 4800)):
            with self.subTest(n=n, single=single, at=at):
                seq = signals([100]*n, single, at)
                out = run(seq)[-1]
                self.assertEqual((out["carry"][-1], out["budget"][-1]), (0, 100))
                self.assertEqual(statuses(out), ["fits", "window", "window"])
                self.assertEqual((out["spent"][-1], out["left"][-1]), (100, 0))
                again = run([*seq, seq[-1]])[-1]
                self.assertEqual(statuses(again), ["held", "window", "window"])
                self.assertEqual(again["active"], 1)

    def test_original_three_balances_and_committed_requests(self):
        for single, n in product((False, True), (1, 2, 3)):
            for mode in ("refused", "reserved", "accepted", "unknown"):
                with self.subTest(n=n, single=single, mode=mode):
                    seq = signals([100]*n, single, prior=mode)
                    prev, now = run(seq)[-2:]
                    self.assertEqual(prev["carry"][-1], n*860)
                    self.assertEqual((now["carry"][-1], now["budget"][-1]), (0, 100))
                    self.assertEqual(statuses(now).count("fits"), int(mode == "refused"))
                    self.assertEqual(now["spent"][-1], 100)
                    self.assertEqual(now["active"], 1)

    def test_actual_below_estimate_retains_the_exact_surplus(self):
        for single, n in product((False, True), (1, 2, 3)):
            seq = signals([80]*n, single, prior="accepted")
            u = 20*n
            seq[-1]["requests"] = [ask(n+2, u+1, single), ask(n+3, u, single)]
            last = run(seq)[-1]
            self.assertEqual(statuses(last), ["window", "fits"])
            self.assertEqual((last["carry"][-1], last["budget"][-1], last["left"][-1]),
                             (u, 100+u, 0))

    def test_fraction_reference(self):
        # (4 + 16 + 64) x 2 layouts x 2 corrections.
        for n in (1, 2, 3):
            for actual, single, target in product(product((0, 80, 100, 120), repeat=n),
                                                  (False, True), (0, 27000)):
                with self.subTest(actual=actual, single=single, target=target):
                    carry, cap = reference(actual, target)
                    seq = signals(actual, single, target=target, prior="accepted")
                    seq[-1]["requests"] = []
                    out = run(seq)[-1]
                    self.assertEqual((out["carry"][-1], out["budget"][-1]), (carry, cap))
                    self.assertEqual(out["spent"][-1], 100)

    def test_empty_or_no_seats_preserves_correction(self):
        for single, target, idle in product((False, True), (0, 27000), ("empty", "no-seat")):
            seq = signals([100], single, 1200, target)
            last = seq[-1]
            requests = last["requests"]
            if idle == "empty":
                last["requests"] = []
            else:
                last["seats"] = 0
            seq.append(dict(now=602, meter=frame(602, 100, 150, single=single), requests=requests))
            prev, out = run(seq)[-2:]
            self.assertEqual(statuses(prev), [] if idle == "empty" else ["no-seat"]*3)
            for view in (prev, out):
                self.assertEqual((view["carry"][-1], view["budget"][-1]),
                                 (6, 112) if target else (0, 100))
            self.assertEqual(statuses(out), ["fits", "window", "window"])

    def test_confirmed_zero_cost_funds_one_extra_step(self):
        for single in (True, False):
            out = run(signals([0], single, prior="accepted"))[-1]
            self.assertEqual((out["carry"][-1], out["budget"][-1]), (100, 200))
            self.assertEqual(statuses(out), ["held", "fits", "window"])
            self.assertEqual((out["spent"][-1], out["left"][-1]), (200, 0))

    def test_change_between_reserving_and_using(self):
        for single in (True, False):
            seq = signals([100], single, 1200, prior="reserved")
            seq[1]["requests"].append(ask(3, single=single))
            seq[2].update(requests=[], check=[2, 3])
            seq.append(dict(now=602, meter=frame(602, 100, 150, single=single),
                            facts=[fact(3, "refused")], check=[2, 3],
                            requests=[ask(4, single=single)]))
            before, after = run(seq)[-2:]
            self.assertEqual((before["budget"][-1], before["spent"][-1]), (100, 200))
            self.assertEqual(before["checks"], [False, False])
            self.assertEqual(after["checks"], [True, False])
            self.assertEqual((after["active"], after["left"][-1]), (1, 0))
            self.assertEqual(statuses(after), ["window"])

    def test_excess_cost_only_where_missing_from_the_counter(self):
        for covered in (True, False):
            known = 200 if covered else 0
            basis = 4500 if covered else 4600
            u = basis // 47 - 80
            cap = u + (basis-80-u) // 46
            seq = [
                dict(now=0, meter=frame(0, single=True, **event(3000, single=True)),
                     requests=[ask(1, single=True)]),
                dict(now=600, meter=frame(600, known, single=True),
                     facts=[fact(1, "unknown")], requests=[ask(2, 80, True)]),
                dict(now=1200, meter=frame(1200, known+80, single=True),
                     facts=[settled(2, 840, 80, True)], requests=[ask(3, cap+1, True)]),
                dict(now=1201, meter=frame(1201, 280, single=True, **event(0, 3000, True)),
                     facts=[fact(3, "refused"), settled(1, 240 if covered else 1201, 200, True)],
                     requests=[ask(3, cap+1, True), ask(4, cap, True)])]
            out = run(seq)[-1]
            self.assertEqual((out["carry"], out["budget"]), ([u], [cap]))
            self.assertEqual(statuses(out), ["window", "fits"])
            self.assertEqual(out["left"], [0])

    def test_repeat_refusal_attaches_only_to_its_original_attempt(self):
        seq = signals([100], prior="refused")
        refusal = seq[-1]["facts"][0]
        self.assertEqual(run(seq)[-1]["decisions"][0]["ticket"], 3)
        seq.append(dict(now=602, meter=frame(602, 100, 150), facts=[refusal],
                        requests=[ask(2)], check=[3]))
        out = run(seq)[-1]
        self.assertEqual(statuses(out), ["held"])
        self.assertEqual(out["checks"], [True])
        self.assertEqual(out["spent"], [150, 100])
        for bad in (fact(2, "refused", ticket=1), fact(1, "refused"),
                    fact(4, "refused", ticket=3), fact(2, "unknown", ticket=99)):
            with self.assertRaises(ValueError):
                run([*seq, dict(now=603, permission=True, facts=[bad])])

    def test_exhaustion_and_denial_require_different_evidence(self):
        seq = [dict(now=0, meter=frame(0, remaining=[0, 6000])),
               dict(now=1, permission=False),
               dict(now=2, permission=True),
               dict(now=3, meter=frame(3, recovered=[False, True])),
               dict(now=4, meter=frame(4, recovered=[True, False]), requests=[ask(1)])]
        result = run(seq)
        self.assertEqual([r["status"] for r in result],
                         ["exhausted", "blocked", "full-required", "exhausted", "calculated"])
        self.assertEqual(statuses(result[-1]), ["fits"])

    def test_permission_and_freshness(self):
        seq = [dict(now=0, meter=frame(0)),
               dict(now=10, permission=True),
               dict(now=91, permission=True),
               dict(now=92, meter=frame(92, allowed=None)),
               dict(now=93, meter=frame(93, allowed=1)),
               dict(now=94, meter=frame(94, remaining=[5555])),
               dict(now=95, meter=frame(95, single=True)),
               dict(now=96, permission=True),
               dict(now=97, meter=frame(97))]
        self.assertEqual([r["status"] for r in run(seq)],
                         ["calculated", "calculated", "stale", "permission-unknown", "invalid",
                          "invalid", "limits-changed", "full-required", "calculated"])

    def test_conflicting_meter_and_wrong_event_hold(self):
        f = frame(0, **event(1200))
        seq = [dict(now=0, meter=f), dict(now=1, meter=frame(0, spent=100)),
               dict(now=2, meter=f), dict(now=3, meter=frame(3, **event(0, 1300))),
               dict(now=4, meter=frame(4, **event(0, 1200))),
               dict(now=5, meter=frame(5, through=[5, 0]))]
        self.assertEqual([r["status"] for r in run(seq)],
                         ["calculated", "out-of-order", "out-of-order", "reset-change",
                          "calculated", "watermark"])

    def test_omission_never_cancels_a_reset(self):
        seq = [dict(now=0, meter=frame(0, **event(1200)), requests=[ask(1)]),
               dict(now=600, meter=frame(600)),
               dict(now=1200, meter=frame(1200, recovered=[True, False])),
               dict(now=1201, meter=frame(1201, recovered=[False, True]),
                    requests=[ask(2)])]
        result = run(seq)
        self.assertEqual(result[2]["status"], "reset-unverified")
        self.assertEqual(result[3]["carry"], [150, 0])
        self.assertEqual(statuses(result[3]), ["fits"])

    def test_exact_boundary_requires_recovery_of_that_quota(self):
        for single in (True, False):
            for clock in (600, 601):
                seq = [
                    dict(now=0, meter=frame(0, single=single, max_age=900,
                                            **event(600, single=single)),
                         requests=[ask(1, single=single)]),
                    dict(now=clock, permission=True, facts=[settled(1, 240, single=single)],
                         requests=[ask(2, single=single)]),
                    dict(now=clock+1, meter=frame(clock+1, 100, 150, single=single,
                                                  recovered=[False] if single else [True, False]),
                         requests=[ask(2, single=single)]),
                    dict(now=clock+2, meter=frame(clock+2, 0, 150, single=single,
                                                  recovered=[True] if single else [False, True]),
                         requests=[ask(1, single=single), ask(2, single=single)])]
                before, due, partial, ok = run(seq)
                self.assertEqual(before["end"], 600)
                for out in (due, partial):
                    self.assertEqual(out["status"], "reset-unverified")
                    self.assertEqual((out["left"], out["decisions"]), (None, []))
                self.assertEqual(ok["carry"][-1], 0)
                self.assertEqual(statuses(ok), ["done", "fits"])

    def test_anonymous_correction_needs_same_axis_period_and_time(self):
        for single in (True, False):
            for variant in ("same", "late", "named", "period", "unverified", "axis"):
                if single and variant == "axis":
                    continue
                seq = signals([100], single, 1200)
                old, new = seq[0]["meter"], seq[-1]["meter"]
                del old["event"], new["event"]
                if variant == "late":
                    new["replaces"][-1] += 1
                elif variant == "named":
                    new["event"] = ["B"] if single else ["", "B"]
                elif variant == "period":
                    new["resets"][-1] += 1
                elif variant == "unverified":
                    new["verified"][-1] = False
                elif variant == "axis":
                    new.update(verified=[True, False], replaces=[1200, 0])
                out = run(seq)[-1]
                if variant == "same":
                    self.assertEqual((out["carry"][-1], out["budget"][-1]), (0, 100))
                    self.assertEqual(statuses(out), ["fits", "window", "window"])
                else:
                    self.assertEqual(out["status"], "period" if variant == "period"
                                     else "reset-change")
                    self.assertEqual((out["left"], out["decisions"]), (None, []))

    def test_shorter_horizon_never_reopens_a_closed_allocation(self):
        seq = signals([100]*3, True, 3000, 27000)
        seq[-1]["requests"] = []
        seq += [dict(now=1802, meter=frame(1802, 300, single=True, **event(2400, 27000, True))),
                dict(now=1803, meter=frame(1803, 300, single=True, **event(0, 2400, True)))]
        a, b, c = run(seq)[-3:]
        self.assertEqual([x["carry"] for x in (a, b, c)], [[18], [18], [0]])
        self.assertEqual(c["budget"], [100])

    def test_ordinary_next_signal_and_replay(self):
        for single, restart in product((False, True), (600, 1200)):
            seq = [dict(now=0, meter=frame(0, single=single), requests=[ask(1, single=single)]),
                   dict(now=240, meter=frame(240, 100, 150, single=single),
                        facts=[settled(1, 240, single=single)], requests=[ask(2, single=single)]),
                   dict(now=restart, meter=frame(restart, 100, 150, single=single),
                        requests=[ask(1, single=single), ask(2, single=single)])]
            first, wait, next_step = run(seq)
            self.assertEqual(first["budget"], [100] if single else [300, 100])
            self.assertEqual(statuses(wait), ["window"])
            self.assertEqual(statuses(next_step), ["done", "fits"])
            self.assertEqual(next_step["cycle"], 2)
            self.assertEqual(run(json.loads(json.dumps(seq))), [first, wait, next_step])

    def test_loss_of_seats_and_expiration_between_checks(self):
        seq = [dict(now=0, meter=frame(0), requests=[ask(1)]),
               dict(now=1, meter=frame(1), seats=0, check=[1]),
               dict(now=2, meter=frame(2), check=[1]),
               dict(now=361, meter=frame(361), check=[1])]
        out = run(seq)
        self.assertEqual([r["checks"] for r in out[1:]], [[False], [True], [False]])
        self.assertEqual([r["active"] for r in out], [1]*4)

    def test_conflicting_confirmation_cannot_free_a_charge(self):
        seq = [dict(now=0, meter=frame(0), requests=[ask(1)]),
               dict(now=1, permission=True, facts=[fact(1, "accepted")])]
        with self.assertRaises(ValueError):
            run([*seq, dict(now=2, permission=True, facts=[fact(1, "refused")])])
        seq.append(dict(now=240, meter=frame(240, 100, 150), facts=[settled(1, 240)]))
        same = run([*seq, seq[-1]])[-1]
        self.assertEqual((same["active"], same["spent"]), (0, [150, 100]))
        with self.assertRaises(ValueError):
            run([*seq, dict(now=241, permission=True, facts=[settled(1, 240, 99)])])

    def test_one_weekly_quota_is_explicit(self):
        for value in (None, [], ["short"], ["weekly", "short"]):
            first = frame(0, single=True, limits=value)
            result = run([dict(now=0, meter=first, requests=[ask(1, single=True)])])[0]
            self.assertEqual(result["status"], "limits-unknown")
            self.assertEqual(result["decisions"], [])
        out = run([dict(now=0, meter=frame(0, single=True), requests=[ask(1, single=True)])])
        self.assertEqual(out[0]["budget"], [100])

    def test_empty_input_and_invalid_shapes(self):
        self.assertEqual(run([]), [])
        idle = run([dict(now=0, meter=frame(0))])[0]
        self.assertEqual((idle["cycle"], idle["active"], idle["budget"]), (0, 0, []))
        for arg in ({"through": []}, {"allowed": 1}, {"announced": []}, {"remaining": [-1, 2]},
                    {"rate": [0, False]}, {"measured": 1}, {"lag": -1}):
            f = frame(0)
            f.update(arg)
            self.assertEqual(run([dict(now=0, meter=f)])[0]["status"], "invalid")
        with self.assertRaises(ValueError):
            run([dict(now=1, meter=frame(1)), dict(now=0, meter=frame(0))])

    def test_independent_expiry_on_one_axis(self):
        first = frame(0, **event(9600))
        after = frame(7200, 100, 150, resets=[14400, 28800], recovered=[True, False])
        seq = [dict(now=0, meter=first, requests=[ask(1)]),
               dict(now=7200, meter=after, facts=[settled(1, 240)], requests=[ask(2)])]
        result = run(seq)[-1]
        self.assertEqual(result["carry"], [0, 200])
        self.assertEqual(result["cycle"], 2)

    def test_longer_chains_and_varied_costs(self):
        g = random.Random(101)
        for n, single, target in product(range(1, 8), (False, True), (0, 27000)):
            for _ in range(64):
                actual = [g.randint(0, 200) for _ in range(n)]
                seq = signals(actual, single, 4800, target, prior="accepted")
                seq[-1]["requests"] = []
                u, cap = reference(actual, target)
                out = run(seq)[-1]
                self.assertEqual((out["carry"][-1], out["budget"][-1], out["spent"][-1]),
                                 (u, cap, 100), (actual, single, target))

    def test_competing_steps_never_exceed_seats_or_balances(self):
        g = random.Random(102)
        for single in (True, False):
            for _ in range(1024):
                r, q = g.randint(1, 10000), g.randint(1, 10000)
                f = frame(0, single=single, remaining=[r] if single else [q, r])
                requests = [ask(i+1, g.randint(1, 500), single) for i in range(5)]
                seats = g.randint(0, 5)
                out = run([dict(now=0, meter=f, requests=requests)], seats=seats)[0]
                selected = [a for a, status in zip(requests, statuses(out)) if status == "fits"]
                self.assertEqual(len(selected), out["active"])
                self.assertLessEqual(len(selected), seats)
                self.assertEqual([sum(job["cost"][i] for job in selected)
                                  for i in range(len(f["limits"]))], out["spent"])
                if selected:
                    self.assertTrue(all(x <= cap for x, cap in zip(out["spent"], out["budget"])))
                    self.assertLessEqual(out["spent"][-1], max(0, r-1200))
                    if not single:
                        self.assertLessEqual(out["spent"][0], max(0, q-1400))


class TestEstimate(unittest.TestCase):
    def test_late_cost_and_cancellation_on_either_side_of_a_quote(self):
        for single, moved, fresh in product((False, True), repeat=3):
            with self.subTest(single=single, moved=moved, fresh=fresh):
                seq = late_cost(single, moved, fresh)
                trace = run(seq)
                if not moved:
                    self.assertEqual((trace[4]["carry"][-1], trace[4]["budget"][-1]), (20, 120))
                quote, final = trace[5], trace[-1]
                self.assertEqual(statuses(quote), ["fits"])
                self.assertNotIn("ticket", quote["decisions"][0])
                self.assertEqual((final["carry"][-1], final["budget"][-1]), (17, 114))
                self.assertEqual(final["spent_before"][-1], 0)
                self.assertEqual(final["available_before"][-1], 4520 if fresh else
                                 (4519 if moved else 4518))
                self.assertEqual(statuses(final), ["window", "fits"])
                self.assertEqual(final["left"][-1], 0)
                self.assertEqual(final["parallel_limit"], 1)
                self.assertTrue(all(x["launch_authorized"] is False for x in trace))
                # Both actual debits are retained. The withdrawn estimate is not a debit.
                again = dict(seq[-1], requests=[ask(k, 114, single) for k in (1, 2, 4)])
                self.assertEqual(statuses(run([*seq, again])[-1]), ["done", "done", "fits"])
                self.assertEqual(run([*seq, seq[-1]])[-1], final)

    def test_late_fact_never_releases_an_actual_or_unknown_reservation(self):
        for state in ("unknown", "accepted", "reserved"):
            seq = late_cost()
            seq[5]["preview"] = False
            if state != "reserved":
                seq[-1]["facts"].append(fact(4, state))
            seq[-1]["check"] = [4]
            out = run(seq)[-1]
            self.assertEqual(out["checks"], [False])
            self.assertEqual((out["spent_before"], out["budget"]), ([115], [114]))
            self.assertEqual(statuses(out), ["held", "window"])
            self.assertEqual(out["parallel_limit"], 0)
            if state == "reserved":
                follow = dict(now=1204, permission=True, facts=[fact(4, "refused")],
                              requests=[ask(4, 115, True), ask(5, 114, True)])
                self.assertEqual(statuses(run(seq + [follow])[-1]), ["window", "fits"])

    def test_stale_watermark_does_not_override_newer_costs(self):
        seq = late_cost(moved=True)
        seq[4]["meter"]["through"] = [1201]
        bad, retry = run(seq)[-2:]
        self.assertEqual((bad["status"], bad["unknown"]), ("watermark", ["through"]))
        self.assertEqual((bad["left"], retry["parallel_limit"]), (None, None))
        self.assertEqual(retry["status"], "full-required")

    def test_two_terminals_never_receive_an_authorization(self):
        def batch(steps):
            return dict(now=0, meter=frame(0, single=True), preview=True,
                        requests=[ask(k, 60, True) for k in steps])
        combined = run([batch((1, 2))])[0]
        self.assertEqual((combined["budget"], combined["parallel_limit"]), ([100], 1))
        self.assertEqual(statuses(combined), ["fits", "window"])
        for separate in (batch((1,)), batch((2,))):
            out = run([separate])[0]
            self.assertEqual(out["parallel_limit"], 1)
            self.assertIs(out["launch_authorized"], False)
            self.assertNotIn("ticket", out["decisions"][0])
        self.assertIs(combined["launch_authorized"], False)
        self.assertEqual(run([batch((1, 2))]*2), [combined]*2)

    def test_priority_precedes_input_order_and_never_uses_forecast_twice(self):
        for seats, expected in ((1, ["fits", "no-seat", "priority"]),
                                (2, ["fits", "fits", "no-seat"])):
            steps = [dict(ask(i, 50, True), priority=p) for i, p in
                     ((1, "ordinary"), (2, "personal"), (3, "interactive"))]
            out = run([dict(now=0, meter=frame(0, single=True), requests=steps)], seats)[0]
            self.assertEqual([x["step"] for x in out["decisions"]], [3, 2, 1])
            self.assertEqual(statuses(out), expected)
            self.assertEqual(out["reserve_before"], [1200])
            self.assertEqual(out["available"], [4800-50*seats])
            self.assertEqual(out["parallel_limit"], seats)
        steps[2]["cost"] = [4900]
        out = run([dict(now=0, meter=frame(0, single=True), requests=steps)])[0]
        self.assertEqual(statuses(out), ["insufficient", "priority", "priority"])
        self.assertEqual(out["parallel_limit"], 0)

    def test_reference_windows_and_useful_work_bound(self):
        for changes, length, budget, count in (
                ({}, 600, [300, 100], 1),
                (dict(remaining=[5000, 3600]), 1200, [600, 100], 1),
                (dict(announced=[0, 7200]), 600, [300, 100], 1),
                (event(7200), 600, [300, 400], 2)):
            out = run([dict(now=0, meter=frame(0, **changes),
                            requests=[ask(1), ask(2), ask(3)])])[0]
            self.assertEqual(out["window_seconds"], length)
            self.assertEqual(out["reserve_before"], [1400, 1200])
            self.assertEqual(out["available_before"], [3600, 2400 if length == 1200 else 4800])
            self.assertEqual((out["budget"], out["parallel_limit"]), (budget, count))
        one = run([dict(now=0, meter=frame(0, **event(7200)), requests=[ask(8)])])[0]
        self.assertEqual(one["parallel_limit"], 1)

    def test_incomplete_measurement_hides_money_and_time(self):
        for key in ("remaining", "lag", "personal", "max_age", "allowed", "limits",
                    "external", "error", "rate", "measured", "resets", "through"):
            damaged = frame(1)
            del damaged[key]
            out = run([dict(now=0, meter=frame(0), requests=[ask(1)]),
                       dict(now=1, meter=damaged, requests=[ask(2)])])[-1]
            self.assertIn(key, out["unknown"])
            for name in ("left", "budget", "reserve_before", "available_before",
                         "window_seconds", "parallel_limit"):
                self.assertIsNone(out[name])
            self.assertIs(out["launch_authorized"], False)
            self.assertNotIn("end", out)
            self.assertEqual(out["decisions"], [])
        out = run([dict(now=0, permission=True, requests=[ask(1)])])[0]
        self.assertEqual(out["unknown"], ["meter"])

    def test_exhaustion_and_partial_readings_after_denial(self):
        initial = frame(0, remaining=[0, 6000])
        partial = frame(5, recovered=[True, False])
        del partial["lag"]
        seq = [dict(now=0, meter=initial),
               dict(now=1, permission=False),
               dict(now=2, permission=True),
               dict(now=3, meter=frame(3)),
               dict(now=5, meter=partial),
               dict(now=6, permission=True),
               dict(now=7, meter=frame(7, recovered=[False, True])),
               dict(now=8, meter=frame(8, recovered=[True, False]), requests=[ask(1)])]
        result = run(seq)
        self.assertEqual([x["status"] for x in result],
                         ["exhausted", "blocked", "full-required", "exhausted", "incomplete",
                          "full-required", "exhausted", "calculated"])
        self.assertTrue(all(x["budget"] is None for x in result[:-1]))
        self.assertEqual(result[-1]["parallel_limit"], 1)


class TestPartialExhaustion(unittest.TestCase):
    @staticmethod
    def point(now, remaining, recovery=(False, False), **kw):
        f = frame(now, remaining=remaining, recovered=list(recovery))
        f.update(kw)
        return dict(now=now, meter=f, preview=True, requests=[ask(1, 60)])

    def test_partial_zero_binds_just_its_own_quota_across_replays(self):
        for axis, repeat, prefix, omit_lag, peer in product(range(2), repeat=5):
            with self.subTest(axis=axis, repeat=repeat, prefix=prefix, omit_lag=omit_lag,
                              peer=peer):
                values = [None, None]
                values[axis] = 0
                neighbor = [False, False]
                neighbor[1-axis] = bool(peer)
                recovered = [False, False]
                recovered[axis] = True
                full = [5000, 6000]
                partial = self.point(60, values)
                if omit_lag:
                    del partial["meter"]["lag"]
                seq = [dict(now=0, meter=frame(0))]*prefix + [partial]*(1+repeat)
                seq.extend([self.point(61, full, neighbor), self.point(62, full, recovered)])
                out = run(seq)
                for bad in out[prefix:-1]:
                    self.assertIsNone(bad["budget"])
                    self.assertIsNone(bad["parallel_limit"])
                    self.assertEqual(bad["decisions"], [])
                    self.assertIs(bad["launch_authorized"], False)
                self.assertEqual(out[-2]["status"], "exhausted")
                self.assertEqual(statuses(out[-1]), ["fits"])
                self.assertEqual(out[-1]["parallel_limit"], 1)
                self.assertEqual(run(json.loads(json.dumps(seq))), out)

    def test_each_of_two_zeros_needs_its_own_recovery(self):
        full = [5000, 6000]
        for first, source in product((0, 1), ("both", "partial", "separate")):
            own = [first == 0, first == 1]
            other = list(reversed(own))
            seq = [self.point(0, full)]
            if source == "separate":
                seq += [self.point(59, [0, None]), self.point(60, [None, 0])]
            else:
                seq.append(self.point(60, [0, 0]))
                if source == "partial":
                    del seq[-1]["meter"]["rate"]
            seq.extend([self.point(61, full, own), self.point(62, full, own),
                        self.point(63, full, other)])
            out = run(seq)
            self.assertEqual([x["status"] for x in out[-3:]],
                             ["exhausted", "exhausted", "calculated"])
            self.assertTrue(all(x["budget"] is None for x in out[1:-1]))
            self.assertEqual(statuses(out[-1]), ["fits"])

    def test_elapsed_time_old_reading_or_incomplete_positive_is_not_recovery(self):
        full, right = [5000, 6000], [True, False]
        seq = [self.point(0, full), self.point(60, [0, None]),
               self.point(61, full, right, measured=60, through=[60, 60]),
               dict(now=700, permission=True, preview=True, requests=[ask(1, 60)]),
               self.point(701, [5000, None], right),
               self.point(702, full, right, allowed=False),
               self.point(703, full), self.point(704, full, right)]
        out = run(seq)
        for reading in out[1:-1]:
            self.assertIsNone(reading["budget"])
            self.assertEqual(reading["decisions"], [])
        self.assertEqual(out[-2]["status"], "exhausted")
        self.assertEqual(statuses(out[-1]), ["fits"])

    def test_missing_is_not_zero_and_restoration_cannot_survive_a_new_zero(self):
        full = [5000, 6000]
        for partial in ([None, 6000], [5000, None], [None, None]):
            out = run([self.point(60, partial), self.point(61, full)])
            self.assertIsNone(out[0]["budget"])
            self.assertEqual(statuses(out[1]), ["fits"])
        seq = [self.point(1, [0, 0]), self.point(2, full, [True, False]),
               self.point(3, [0, None]), self.point(4, full, [False, True]),
               self.point(5, full, [True, False])]
        self.assertEqual([x["parallel_limit"] for x in run(seq)], [None]*4 + [1])

    def test_all_pairs_of_observations_against_independent_quota_flags(self):
        # 9 x 9 balance pairs and three independent recovery masks, 5,184 traces.
        masks = list(product((False, True), repeat=2))
        values = list(product((None, 0, 5000), repeat=2))
        for a, b, x, y, z in product(values, values, masks, masks, masks):
            trace = [(a, x), (b, y), ((5000, 6000), z)]
            result = run([self.point(t, list(q), mask)
                          for t, (q, mask) in enumerate(trace, 1)])
            blocked = [False, False]
            for (q, mask), out in zip(trace, result):
                for i in (0, 1):
                    if q[i] == 0:
                        blocked[i] = True
                    elif None not in q and mask[i]:
                        blocked[i] = False
                suitable = None not in q and not any(blocked)
                self.assertIs(out["launch_authorized"], False)
                self.assertEqual(out["parallel_limit"], 1 if suitable else None, trace)
                if not suitable:
                    self.assertIsNone(out["budget"])
                    self.assertEqual(out["decisions"], [])

    def test_through_period_change_and_recovery_of_one_weekly_limit(self):
        a = self.point(60, [0, None])
        b = self.point(7200, [5000, 6000], resets=[14400, 28800])
        c = self.point(7201, [5000, 6000], [True, False], resets=[14400, 28800])
        self.assertEqual([x["parallel_limit"] for x in run([a, b, c])], [None, None, 1])
        part = frame(60, single=True, remaining=[0])
        del part["lag"]
        trace = [dict(now=60, meter=part)]
        for t, flag in ((61, False), (62, True)):
            trace.append(dict(now=t, meter=frame(t, single=True, recovered=[flag]),
                              requests=[ask(1, 60, True)], preview=True))
        self.assertEqual([x["parallel_limit"] for x in run(trace)], [None, None, 1])


class TestRedelivery(unittest.TestCase):
    @staticmethod
    def trace(axis, missing="lag", repeats=(70,), stamp=65, received=72,
              proof="own", denied=False, first=60):
        zeros = [None, None]
        zeros[axis] = 0
        bad = frame(60, remaining=zeros, allowed=not denied)
        if missing:
            del bad[missing]
        ok = [False, False]
        if proof != "neither":
            ok[axis if proof == "own" else 1-axis] = True
        events = [dict(now=0, meter=frame(0))]
        for t in (first, *repeats):
            events.append(dict(now=t, meter=dict(bad)))
        for t, f in ((received, frame(stamp, recovered=ok)), (received+1, frame(received+1))):
            events.append(dict(now=t, meter=f, requests=[ask(1, 60)], preview=True))
        return events

    def test_receive_time_never_moves_a_known_sample(self):
        for axis, key, repeats, denied in product(
                (0, 1), (None, "lag", "max_age", "through", "resets", "error", "external",
                         "rate", "personal", "interactive"), ((), (70,), (65, 70, 71)),
                (True, False)):
            with self.subTest(axis=axis, key=key, repeats=repeats, denied=denied):
                seq = self.trace(axis, key, repeats, denied=denied)
                out = run(seq)
                self.assertEqual([statuses(x) for x in out[-2:]], [["fits"], ["fits"]])
                self.assertEqual([x["parallel_limit"] for x in out[-2:]], [1, 1])
                self.assertTrue(all(x["budget"] is None for x in out[1:-2]))
                self.assertTrue(all(x["launch_authorized"] is False for x in out))
                self.assertEqual(out[-2:], run(self.trace(axis, key, (), denied=denied))[-2:])
        for axis in (0, 1):
            # Even a delayed first copy carries its original measurement time.
            a = run(self.trace(axis, repeats=(), first=70))
            self.assertEqual(a[-2:], run(self.trace(axis))[-2:])

    def test_own_measurement_must_be_newer_and_fresh(self):
        for axis, stamp, proof in product((0, 1), (59, 60, 61, 65, 71),
                                           ("own", "neither", "neighbor")):
            out = run(self.trace(axis, stamp=stamp, proof=proof))
            expected = 1 if stamp > 60 and proof == "own" else None
            self.assertEqual([x["parallel_limit"] for x in out[-2:]], [expected]*2)
        for axis, age in product((0, 1), (90, 91)):
            out = run(self.trace(axis, received=65+age))
            self.assertEqual(out[-2]["parallel_limit"], 1 if age == 90 else None)
            self.assertEqual(out[-1]["parallel_limit"], 1 if age == 90 else None)

    def test_older_replay_never_relaxes_a_newer_boundary(self):
        for axis in (0, 1):
            seq = self.trace(axis)
            recent = frame(68)
            del recent["external"]
            seq.insert(2, dict(now=69, meter=recent))
            first = run(seq)
            self.assertEqual(first[-2]["status"], "out-of-order")
            self.assertEqual(first[-1]["status"], "exhausted")
            seq[-2]["meter"]["measured"] = 69
            self.assertEqual(statuses(run(seq)[-2]), ["fits"])

    def test_explicit_permission_denial_and_undated_sample_keep_their_own_time(self):
        for stop in (dict(permission=False), dict(meter={"allowed": False})):
            seq = [dict(now=0, meter=frame(0)),
                   dict(now=70, **stop),
                   dict(now=71, meter=frame(60, allowed=False)),
                   dict(now=72, meter=frame(65), preview=True, requests=[ask(1)]),
                   dict(now=73, meter=frame(71), preview=True, requests=[ask(1)])]
            out = run(seq)
            self.assertIsNone(out[-2]["parallel_limit"])
            self.assertEqual(statuses(out[-1]), ["fits"])

    def test_exact_repeat_after_recovery_preserves_all_later_evidence(self):
        for axis, denied, field in product((0, 1), (False, True), ("lag", "external", None)):
            seq = self.trace(axis, missing=field, repeats=(), stamp=65, received=67,
                             denied=denied)[:-1]
            old = dict(reversed(list(seq[1]["meter"].items())))
            repeats = [dict(now=t, meter=old, preview=True, requests=[ask(8, 60)])
                       for t in (70, 71)]
            query = dict(now=72, permission=True, requests=[ask(1, 60)], preview=True)
            out = run(seq + repeats + [query])
            for step in out[-3:-1]:
                self.assertIsNone(step["budget"])
                self.assertEqual(step["decisions"], [])
            self.assertEqual(out[-1], run(seq + [query])[-1])
            self.assertEqual(statuses(out[-1]), ["fits"])
            latest = dict(old, measured=73, through=[73, 73])
            fresh_zero = dict(now=73, meter=latest)
            later = [dict(now=74, meter=frame(74), preview=True, requests=[ask(1, 60)]),
                     dict(now=75, meter=frame(75, recovered=[axis == 0, axis == 1]),
                          preview=True, requests=[ask(1, 60)])]
            out = run(seq + repeats + [query, fresh_zero, dict(now=74, meter=old)] + later)
            self.assertIsNone(out[-2]["parallel_limit"])
            self.assertEqual(statuses(out[-1]), ["fits"])

    def test_repeat_after_recovery_does_not_hide_a_contradiction_or_new_denial(self):
        seq = self.trace(0, repeats=(), stamp=65, received=67)[:-1]
        old = seq[1]["meter"]
        contradictory = dict(old, remaining=[None, 0])
        with self.assertRaises(ValueError):
            run(seq + [dict(now=70, meter=contradictory)])
        seq += [dict(now=68, permission=False), dict(now=70, meter=old),
                dict(now=72, permission=True, requests=[ask(1, 60)], preview=True)]
        self.assertEqual(run(seq)[-1]["status"], "full-required")

    def test_missing_time_cannot_confirm_recovery(self):
        seq = self.trace(0, repeats=())
        del seq[-2]["meter"]["measured"]
        out = run(seq)
        self.assertEqual(out[-2]["unknown"], ["measured"])
        self.assertEqual(out[-1]["status"], "exhausted")

    def test_duplicates_between_the_two_recoveries_preserve_both_facts(self):
        for first in (0, 1):
            partials = [frame(60, remaining=[0, None]), frame(63, remaining=[None, 0])]
            del partials[0]["lag"]
            del partials[1]["through"]
            seq = [dict(now=0, meter=frame(0)),
                   dict(now=60, meter=partials[0]), dict(now=63, meter=partials[1]),
                   dict(now=66, meter=frame(64, recovered=[first == 0, first == 1]))]
            last = dict(now=72, meter=frame(65, recovered=[first == 1, first == 0]),
                        preview=True, requests=[ask(1, 60)])
            original = run(seq + [last])[-1]
            self.assertEqual(statuses(original), ["fits"])
            for index in ((0,), (1,), (1, 0), (0, 1)):
                copies = [dict(now=70, meter=partials[k]) for k in index]
                self.assertEqual(run(seq + copies + [last])[-1], original)

    def test_full_zero_and_nonzero_partial_obey_the_same_time_rule(self):
        for value in (0, 1500):
            for missing in ("lag", "rate", "measured", None):
                old = frame(60, remaining=[value, 6000])
                if missing:
                    del old[missing]
                seq = [dict(now=60, meter=old), dict(now=70, meter=old),
                       dict(now=72, meter=frame(65, recovered=[True, False]),
                            preview=True, requests=[ask(1)])]
                if value == 0 and missing == "measured":
                    with self.assertRaises(ValueError):
                        run(seq)
                elif missing == "measured":
                    self.assertIsNone(run(seq)[-1]["budget"])
                else:
                    self.assertEqual(run(seq)[-1], run(seq[::2])[-1])
                    self.assertEqual(statuses(run(seq)[-1]), ["fits"])


class TestTerminal(unittest.TestCase):
    def invoke(self, contents):
        # Restrict the example to the interpreter and the single source file.
        return subprocess.run([sys.executable, "-IBS", str(SCRIPT)], input=contents,
                              cwd=ROOT, env={}, capture_output=True, timeout=10)

    def test_no_service_or_local_module_imports(self):
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(x.name for x in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                names.add(node.module)
        self.assertLessEqual(names, {"copy", "dataclasses", "decimal", "typing", "json", "sys"})

    def test_two_processes_same_input_same_bytes(self):
        data = EXAMPLE.read_bytes()
        first, replay = self.invoke(data), self.invoke(data)
        self.assertEqual((first.returncode, replay.returncode), (0, 0))
        self.assertEqual(first.stdout, replay.stdout)
        out = json.loads(first.stdout)
        trace = calculate(**json.loads(data))
        self.assertEqual(out, trace[-1])
        self.assertEqual(trace[-2]["carry"], [2580])
        self.assertEqual((out["carry"], out["budget"]), ([0], [100]))
        self.assertEqual(statuses(out), ["fits", "window", "window"])
        self.assertIs(out["launch_authorized"], False)

    def test_late_example_is_reproducible_in_one_command(self):
        data = LATE.read_bytes()
        self.assertEqual(json.loads(data)["events"], late_cost(fresh=True))
        answer = self.invoke(data)
        self.assertEqual((answer.returncode, answer.stderr), (0, b""))
        out = json.loads(answer.stdout)
        self.assertEqual(out, run(late_cost(fresh=True))[-1])
        self.assertEqual((out["reserve_before"], out["available_before"]), ([1400], [4520]))
        self.assertEqual((out["carry"], out["budget"]), ([17], [114]))
        self.assertEqual(statuses(out), ["window", "fits"])
        self.assertEqual(out["parallel_limit"], 1)
        self.assertIs(out["launch_authorized"], False)

    def test_two_independent_processes_cannot_claim_any_real_budget(self):
        # Both processes have only a copy of the same counters.
        procs = [subprocess.Popen([sys.executable, "-IBS", str(SCRIPT)], cwd=ROOT, env={},
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) for _ in range(2)]
        try:
            for uid, proc in enumerate(procs, 1):
                data = dict(tick=600, seats=3, events=[
                    dict(now=0, meter=frame(0, single=True), preview=True,
                         requests=[ask(uid, 60, True)])])
                result, errors = proc.communicate(json.dumps(data).encode(), timeout=10)
                self.assertEqual((proc.returncode, errors), (0, b""))
                out = json.loads(result)
                self.assertEqual((out["budget"], out["parallel_limit"]), ([100], 1))
                self.assertIs(out["launch_authorized"], False)
                self.assertEqual(out["decisions"], [{"step": uid, "status": "fits"}])
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()

    def test_missing_fields_have_names_and_no_estimate(self):
        first = json.loads(LATE.read_bytes())
        for part in ("tick", "seats", "requests.seconds", "requests.cost", "facts.actual"):
            data = json.loads(json.dumps(first))
            if "." in part:
                group, field = part.split(".")
                del data["events"][-1][group][0][field]
            else:
                del data[part]
            result = self.invoke(json.dumps(data).encode())
            self.assertEqual(result.returncode, 0)
            out = json.loads(result.stdout)
            self.assertEqual(out["unknown"], [part])
            self.assertIs(out["launch_authorized"], False)
            self.assertIsNone(out["budget"])
            self.assertIsNone(out["parallel_limit"])

    def test_unattributable_zero_rejects_the_trace_without_partial_estimate(self):
        for bad in (dict(limits=None), dict(limits=["weekly", "short"]),
                    dict(remaining=[0]), dict(remaining=[0, None, 1000]),
                    dict(remaining=[0, "missing"]), dict(remaining=[False, None]),
                    dict(measured=None), dict(measured=90)):
            frame60 = frame(60, remaining=[0, None])
            frame60.update(bad)
            data = dict(tick=600, seats=3, events=[
                dict(now=0, meter=frame(0), requests=[ask(1)], preview=True),
                dict(now=60, meter=frame60),
                dict(now=61, meter=frame(61), requests=[ask(2)])])
            result = self.invoke(json.dumps(data).encode())
            self.assertEqual((result.returncode, result.stdout), (2, b""), bad)
            self.assertEqual(json.loads(result.stderr),
                             {"status": "inconsistent-exhaustion", "launch_authorized": False})

    def test_malformed_trace_returns_no_partial_decision(self):
        ok = json.loads(EXAMPLE.read_bytes())
        ok["events"].append({"now": 1802, "facts": [fact(999, "accepted")]})
        for data in (b"{", b'{"events":[],"seats":3,"tick":1,"tick":2}',
                     json.dumps(ok).encode(), b'{"unrecognized":"private-placeholder"}'):
            result = self.invoke(data)
            self.assertEqual((result.returncode, result.stdout), (2, b""))
            self.assertEqual(json.loads(result.stderr),
                             {"status": "invalid-scenario", "launch_authorized": False})


if __name__ == "__main__":
    unittest.main()
