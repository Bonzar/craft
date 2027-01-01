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
                self.assertEqual(statuses(out), ["reserved", "window", "window"])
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
                    self.assertEqual(statuses(now).count("reserved"), int(mode == "refused"))
                    self.assertEqual(now["spent"][-1], 100)
                    self.assertEqual(now["active"], 1)

    def test_actual_below_estimate_retains_the_exact_surplus(self):
        for single, n in product((False, True), (1, 2, 3)):
            seq = signals([80]*n, single, prior="accepted")
            u = 20*n
            seq[-1]["requests"] = [ask(n+2, u+1, single), ask(n+3, u, single)]
            last = run(seq)[-1]
            self.assertEqual(statuses(last), ["window", "reserved"])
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
            self.assertEqual(statuses(out), ["reserved", "window", "window"])

    def test_confirmed_zero_cost_funds_one_extra_step(self):
        for single in (True, False):
            out = run(signals([0], single, prior="accepted"))[-1]
            self.assertEqual((out["carry"][-1], out["budget"][-1]), (100, 200))
            self.assertEqual(statuses(out), ["held", "reserved", "window"])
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
            self.assertEqual(statuses(out), ["window", "reserved"])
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
        self.assertEqual(statuses(result[-1]), ["reserved"])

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
        self.assertEqual(statuses(result[3]), ["reserved"])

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
                self.assertEqual(statuses(ok), ["done", "reserved"])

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
                    self.assertEqual(statuses(out), ["reserved", "window", "window"])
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
            self.assertEqual(statuses(next_step), ["done", "reserved"])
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
                selected = [a for a, status in zip(requests, statuses(out)) if status == "reserved"]
                self.assertEqual(len(selected), out["active"])
                self.assertLessEqual(len(selected), seats)
                self.assertEqual([sum(job["cost"][i] for job in selected)
                                  for i in range(len(f["limits"]))], out["spent"])
                if selected:
                    self.assertTrue(all(x <= cap for x, cap in zip(out["spent"], out["budget"])))
                    self.assertLessEqual(out["spent"][-1], max(0, r-1200))
                    if not single:
                        self.assertLessEqual(out["spent"][0], max(0, q-1400))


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
        self.assertLessEqual(names, {"dataclasses", "decimal", "typing", "json", "sys"})

    def test_two_processes_same_input_same_bytes(self):
        data = EXAMPLE.read_bytes()
        first, replay = self.invoke(data), self.invoke(data)
        self.assertEqual((first.returncode, replay.returncode), (0, 0))
        self.assertEqual(first.stdout, replay.stdout)
        out = json.loads(first.stdout)
        self.assertEqual(out, calculate(**json.loads(data)))
        self.assertEqual(out[-2]["carry"], [2580])
        self.assertEqual((out[-1]["carry"], out[-1]["budget"]), ([0], [100]))
        self.assertEqual(statuses(out[-1]), ["reserved", "window", "window"])

    def test_malformed_trace_returns_no_partial_decision(self):
        ok = json.loads(EXAMPLE.read_bytes())
        ok["events"].append({"now": 1802, "facts": [fact(999, "accepted")]})
        for data in (b"{", b'{"events":[],"seats":3,"tick":1,"tick":2}',
                     json.dumps(ok).encode(), b'{"unrecognized":"private-placeholder"}'):
            result = self.invoke(data)
            self.assertEqual((result.returncode, result.stdout), (2, b""))
            self.assertEqual(json.loads(result.stderr), {"status": "invalid-scenario"})


if __name__ == "__main__":
    unittest.main()
