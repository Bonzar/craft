"""Independent observations against the copy-only handover adapter."""
from dataclasses import asdict, replace
from itertools import product
import multiprocessing as mp
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from window_example import Board, T, delivery, item, reading, replay, uid, weekly
from lib.channel import window_budget as budget
from lib.channel.window_runner import Hold, Proof


def contender(path, only, route, barrier, queue, frame):
    board = Board(path, now=frame.measured, only=only)
    runner = board.runner()
    barrier.wait(timeout=20)
    result = runner.signal(route, frame)
    queue.put([d.status for d in result])


class TestPlan(unittest.TestCase):
    def test_reference(self):
        m = reading()
        a = m.usable(T, (0, 0))
        self.assertEqual(a, (3600, 4800))
        p = budget.plan(a, (7200, 28800), (0, 0), (150, 100), 240, 600)
        self.assertEqual(p, (600, (0, 0), (300, 100)))
        p = budget.plan((3450, 4700), (6600, 28200), (150, 0), (150, 100), 240, 600)
        self.assertEqual(p, (600, (150, 0), (450, 100)))

    def test_integer_rounding(self):
        self.assertEqual(budget.upper("1.50001"), 151)
        self.assertEqual(budget.upper("0.001"), 1)
        self.assertEqual(reading().usable(T+1, (0, 0)), (3598, 4799))
        for bad in (-1, 200, "NaN", "Infinity"):
            with self.assertRaises(ValueError):
                budget.upper(bad)

    def test_no_quota_or_short_horizon(self):
        with self.assertRaisesRegex(Hold, "insufficient"):
            budget.plan((200, 99), (7200, 28800), (1, 0), (150, 100), 240, 600)
        with self.assertRaisesRegex(Hold, "checkpoint"):
            budget.plan((200, 200), (239, 28800), (200, 200), (150, 100), 240, 600)
        self.assertEqual(budget.plan((200, 200), (350, 600), (200, 200),
                                     (150, 100), 240, 600).duration, 350)

    def test_bounds(self):
        for a, b, horizon, carry, cost, seconds in product(
                (0, 99, 150, 3600, 10000), (0, 99, 100, 4800, 10000),
                ((180, 600), (1900, 700), (7200, 28800), (777, 9900)),
                ((0, 0), (150, 0), (9000, 9000)), ((150, 100), (1, 1), (100, 253)),
                (1, 240, 1431)):
            try:
                p = budget.plan((a, b), horizon, carry, cost, seconds, 600)
            except Hold:
                self.assertTrue(a < cost[0] or b < cost[1] or seconds > min(horizon))
                continue
            self.assertLessEqual(seconds, p.duration)
            self.assertLessEqual(p.duration, min(horizon))
            self.assertTrue(p.duration == min(horizon) or p.duration % 600 == 0)
            for i, cap in enumerate((a, b)):
                self.assertLessEqual(p.carry[i], p.budget[i])
                self.assertLessEqual(p.budget[i], cap)
                if p.duration < min(horizon):
                    self.assertLessEqual(cost[i], p.budget[i])

    def test_weekly_formula_against_direct_integer_reference(self):
        for available, horizon, unused, cost in product(
                (0, 1, 100, 4700, 4800, 10000), (239, 240, 600, 26400, 28200, 604800),
                (0, 6, 100, 5000), (1, 4, 100)):
            with self.subTest(a=available, h=horizon, u=unused, c=cost):
                if available < cost or horizon < 240:
                    with self.assertRaises(Hold):
                        budget.plan((available,), (horizon,), (unused,), (cost,), 240, 600)
                    continue
                # Enumerate admissible checkpoints, without reusing the solver.
                u = min(unused, available)
                for end in range(600, horizon + 600, 600):
                    width = min(end, horizon)
                    cap = u + (available-u) * width // horizon
                    if cap >= cost:
                        break
                self.assertEqual(budget.plan((available,), (horizon,), (unused,), (cost,), 240, 600),
                                 (width, (u,), (cap,)))


class TestWindow(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.board = Board(td.name)
        self.runner = self.board.runner()

    def step(self, n=0, **changes):
        job = item(n, **changes)
        self.board.add(job)
        return job

    def event(self, at=T, route="scheduled", **kw):
        self.board.time = at
        return self.runner.signal(route, reading(at, **kw))

    def status(self, *a, **kw):
        return [r.status for r in self.event(*a, **kw)]

    def rows(self, query="SELECT * FROM budget_step"):
        with self.runner.transaction() as db:
            return db.execute(query).fetchall()

    def state(self):
        with self.runner.transaction() as db:
            return budget.read(db)

    def test_resume_from_actual_checkpoint(self):
        for missed in (False, True):
            rows = replay(missed)
            self.assertEqual([x["starts"] for x in rows], [1, 1, 2, 2, 2])
            self.assertEqual((rows[1]["value"], rows[1]["next"]), (12, "double"))
            self.assertEqual(rows[2]["t"], 1200 if missed else 600)
            self.assertEqual(rows[-1]["value"], 24)

    def test_empty(self):
        self.assertEqual(self.event(), [])
        self.assertIsNone(self.state()["window"])
        self.assertFalse(self.rows())

    def test_scarce_long_budget(self):
        self.step()
        r = self.event(remaining=(5000, 3600))[0]
        self.assertEqual((r.grant.end, r.grant.budget), (T+1200, (600, 100)))

    def test_priority_and_protected(self):
        self.step(0, priority=2)
        self.step(1, priority=1)
        self.step(2, priority=0)
        self.assertEqual(self.status(personal=(300, 5100)), ["insufficient"]*3)
        self.assertEqual(self.status(T+1, interactive=(4500, 500)), ["insufficient"]*3)
        results = self.event(T+2)
        self.assertEqual([d.status for d in results], ["started", "window", "window"])
        self.assertEqual(results[0].task, item(2))

    def test_checked_reset_in_one_dimension(self):
        for i in range(3):
            self.step(i)
        rows = self.event(announced=(0, T+7200), verified=(False, True))
        self.assertEqual([d.status for d in rows], ["started", "started", "window"])
        self.assertEqual(rows[0].grant.budget, (300, 400))
        self.assertEqual(rows[0].grant.slots, 2)
        self.assertEqual(rows[1].grant.left, (0, 200))

    def test_tracker_is_not_confirmation(self):
        self.step()
        self.step(1)
        self.assertEqual(self.status(announced=(0, T+7200)), ["started", "window"])
        self.assertEqual(self.status(T+1, announced=(0, T-1), verified=(False, True)),
                         ["unknown", "window"])
        current = self.event(T+2, announced=(0, T+7200), verified=(False, True))
        self.assertEqual(current[1].status, "started")
        self.assertEqual(current[1].grant.cycle, 1)

    def test_exhaustion_survives_time_restart_and_positive_estimate(self):
        self.step()
        self.assertEqual(self.status(remaining=(0, 6000)), ["exhausted"])
        self.runner = self.board.runner()
        self.board.time = T+7201
        self.assertEqual(self.runner.signal("send", None)[0].status, "exhausted")
        periods = (T+14400, T+28800)
        self.assertEqual(self.status(T+7202, resets=periods), ["exhausted"])
        self.assertEqual(self.status(T+7203, resets=periods, recovered=(False, True)),
                         ["exhausted"])
        self.assertEqual(self.status(T+7204, resets=periods, recovered=(True, False)),
                         ["started"])

    def test_missing_is_not_zero(self):
        self.step()
        self.assertEqual(self.runner.signal("write", None)[0].status, "missing")
        self.assertFalse(any(self.state()["frozen"]))
        self.assertEqual(self.status(remaining=(5000,)), ["invalid"])
        self.assertFalse(self.rows())
        self.assertEqual(self.status(T+1, allowed=False), ["blocked"])
        self.assertEqual(self.status(T+2), ["started"])

    def test_no_freshness_by_receipt_time(self):
        self.step()
        self.board.time = T+91
        self.assertEqual(self.runner.signal("scheduled", reading())[0].status, "stale")
        self.assertEqual(self.runner.signal("send", None)[0].status, "stale")
        self.assertEqual(self.runner.signal("send", reading(T+92))[0].status, "invalid")
        self.assertEqual(self.status(T+93), ["started"])

    def test_bounded_fallback(self):
        self.event()
        self.step()
        self.board.time = T+15
        result = self.runner.signal("send", budget.PermissionOnly(True))[0]
        self.assertEqual(result.status, "started")
        self.assertEqual(result.grant.end, T+15+1200)
        self.assertEqual(self.state()["meter"]["measured"], T)

    def test_reject_older_and_conflicting_facts(self):
        self.event(T+5)
        self.step()
        self.assertEqual(self.runner.signal("write", reading(T+4))[0].status, "out-of-order")
        self.assertEqual(self.runner.signal("send", None)[0].status, "out-of-order")
        self.assertEqual(self.status(T+5, remaining=(9000, 9999)), ["out-of-order"])
        self.assertEqual(self.status(T+6, through=(T+5, T)), ["watermark"])
        self.assertEqual(self.status(T+7, resets=(T+7210, T+28800)), ["period"])
        self.assertEqual(self.status(T+4), ["clock"])
        self.assertEqual(self.status(T+8), ["started"])

    def test_confirmed_announcement_still_needs_post_event_observation(self):
        self.event(announced=(T+240, 0), verified=(True, False))
        self.step()
        self.assertEqual(self.status(T+241), ["reset-unverified"])
        self.assertEqual(self.status(T+242, recovered=(True, False)), ["started"])

    def test_incomplete_checkpoint_stops_before_attempt(self):
        self.step()
        self.assertEqual(self.status(route="write", resets=(T+230, T+28800)), ["checkpoint"])
        self.assertFalse(self.rows("SELECT * FROM handover"))
        self.assertFalse(self.rows())
        self.assertEqual(self.status(T+240, route="send"), ["started"])

    def test_same_sample_does_not_mint_more(self):
        self.step()
        self.step(1)
        self.assertEqual(self.status(route="send"), ["started", "window"])
        self.assertEqual(self.status(route="write"), ["unknown", "window"])
        self.assertEqual(len(self.rows("SELECT * FROM handover")), 1)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.state()["cycle"], 1)

    def test_mixed_costs_and_changed_forecast(self):
        self.step(0, cost=(75, 50))
        self.step(1, cost=(225, 50))
        self.board.only = item(0).card
        self.assertEqual(self.status(), ["started"])
        self.board.only = item(1).card
        self.assertEqual(self.status(T+1, personal=(800, 900)), ["window"])
        self.assertEqual(self.status(T+2, personal=(300, 300)), ["started"])
        self.assertEqual(self.state()["cycle"], 1)

    def test_limited_seats_and_unsettled_across_window(self):
        self.runner = self.board.runner(seats=1)
        job = self.step()
        self.step(1)
        self.assertEqual(self.status(), ["started", "no-seat"])
        self.assertEqual(self.status(T+600), ["unknown", "no-seat"])
        self.board.finish(job)
        self.assertEqual(self.status(T+601, remaining=(4850, 5900)), ["started"])

    def test_final_charge_replaces_estimate_exactly_once(self):
        job = self.step(cost=(90, 60))
        self.assertEqual(self.status(), ["started"])
        self.board.time = T+240
        self.board.finish(job, (80, 120))
        self.step(1, cost=(20, 10))
        self.assertEqual(self.status(T+240, through=(T, T)), ["window"])
        self.assertEqual(self.rows("SELECT short,long,settled FROM budget_step"),
                         [(80, 120, T+240)])
        with self.runner.transaction() as db:
            self.assertEqual(budget._usage(db, reading(T+240, through=(T, T+240)), 1),
                             ((80, 0), (80, 120), 0))
        result = self.event(T+600, remaining=(4920, 5880))[0]
        self.assertEqual(result.status, "started")
        self.assertEqual(self.state()["window"]["carry"], [220, 0])

    def test_one_reset_keeps_other_carry(self):
        job = self.step()
        self.event(announced=(0, T+9600), verified=(False, True))
        self.board.time = T+240
        self.board.finish(job)
        self.step(1)
        self.event(T+7200, resets=(T+14400, T+28800), recovered=(True, False))
        self.assertEqual(self.state()["window"]["carry"], [0, 200])

    def test_incomplete_measurement_cannot_fit_existing_debit_twice(self):
        self.step()
        self.assertEqual(self.status(), ["started"])
        self.step(1)
        # Second observed R includes neither the old reservation nor its cost.
        self.assertEqual(self.status(T+600, remaining=(1699, 1399)), ["unknown", "insufficient"])
        self.assertEqual(len(self.rows()), 1)

    def test_old_step_after_restart_with_assignment_and_source_change(self):
        job = self.step()
        self.assertEqual(self.status(route="write"), ["started"])
        self.board.time = T+240
        self.board.finish(job)
        new = replace(job, revision="r5", chat=uid(12), worker=uid(202), source=uid(913))
        with self.board.edit(job.card) as data:
            data["next"] = asdict(new)
        self.runner = self.board.runner()
        self.assertEqual(self.status(T+600), ["done"])
        with self.board.edit(job.card) as data:
            data["history"] = []
        self.assertEqual(self.status(T+601), ["already-reserved"])
        self.assertEqual(len(self.board.get(job.card)["starts"]), 1)

    def test_reassignment_between_read_and_admission(self):
        job = self.step()
        second = replace(job, worker=uid(201), chat=uid(11), revision="r2")
        def changed():
            with self.board.edit(job.card) as data:
                data["next"] = asdict(second)
            return [job]
        with patch.object(self.board, "open", changed):
            self.assertEqual(self.status(route="write"), ["changed"])
        self.assertFalse(self.rows())
        self.assertEqual(self.status(T+10, route="send"), ["started"])
        self.assertEqual(self.board.get(job.card)["starts"], [["sum", "send", uid(11), T+10]])

    def test_reassignment_after_reserving_before_effect(self):
        job = self.step()
        second = replace(job, revision="r3", worker=uid(201), chat=uid(11))
        launch = delivery.launch
        def switch(*args):
            with self.board.edit(job.card) as data:
                data["next"] = asdict(second)
            return launch(*args)
        with patch.object(delivery, "launch", switch):
            self.assertEqual(self.status(route="write"), ["changed"])
        self.assertFalse(self.rows())
        self.assertFalse(self.rows("SELECT * FROM handover"))
        self.assertEqual(self.status(T+1, route="send"), ["started"])
        self.assertEqual(self.board.get(job.card)["starts"][0][2], second.chat)

    def test_actual_evidence_precedes_local_ledger(self):
        job = self.step()
        self.board.start(job, "scheduled")
        self.board.time = T+240
        self.board.finish(job)
        with self.board.edit(job.card) as data:
            data["next"] = asdict(job)
        self.assertEqual(self.status(T+600, "send"), ["done"])
        self.assertFalse(self.rows())
        self.assertEqual(len(self.board.get(job.card)["starts"]), 1)

    def test_no_retry_of_uncertain_outcome_after_restart(self):
        job = self.step()
        self.board.mode = "lost"
        self.assertEqual(self.status(route="send"), ["unknown"])
        self.assertEqual(self.rows("SELECT result FROM delivery_outcome"), [("uncertain",)])
        self.assertIsNone(self.rows()[0][-1])
        self.runner = self.board.runner()
        self.assertEqual(self.status(T+600, "write"), ["unknown"])
        self.board.finish(job)
        self.assertEqual(self.status(T+601), [])
        self.assertEqual(self.rows()[0][-1], T+600)
        self.assertEqual(len(self.board.get(job.card)["starts"]), 1)

    def test_crash_between_debit_and_receipt(self):
        job = self.step()
        with patch.object(self.board, "start", side_effect=SystemExit(87)):
            with self.assertRaises(SystemExit):
                self.event(route="write")
        self.runner = self.board.runner()
        self.assertEqual(self.status(T+600), ["unknown"])
        with self.board.edit(job.card) as data:
            data["next"]["source"] = uid(970)
            data["next"]["revision"] = "r4"
        self.assertEqual(self.status(T+601), ["already-reserved"])
        self.assertEqual(len(self.rows()), 1)
        self.assertFalse(self.board.get(job.card)["starts"])

    def test_mismatching_or_future_proof_does_not_release_cost(self):
        job = self.step()
        self.event()
        for bad in (Proof(replace(job, revision="r3"), T+90, (20, 1)),
                    Proof(job, T+2900, (20, 1)), Proof(job, T-1, (20, 1)),
                    Proof(job, T+90, (-1, 200))):
            with patch.object(self.board, "fact", return_value=bad):
                self.event(T+600)
                self.assertIsNone(self.rows()[0][-1])

    def test_known_busy_releases_only_this_reservation(self):
        job = self.step()
        self.board.mode = "busy"
        self.assertEqual(self.status(route="send"), ["busy"])
        self.assertFalse(self.rows())
        self.assertFalse(self.rows("SELECT * FROM handover"))
        self.board.mode = "normal"
        self.assertEqual(self.status(route="write"), ["started"])
        self.assertEqual(len(self.board.get(job.card)["starts"]), 1)

    def test_refused_commit_cannot_leave_debit_or_attempt(self):
        job = self.step()
        original = budget.reserve
        def refuse(*args):
            original(*args)
            raise Hold("cancelled")
        with patch.object(budget, "reserve", refuse):
            self.assertEqual(self.status(route="send"), ["cancelled"])
        self.assertEqual(self.state()["cycle"], 0)
        self.assertFalse(self.rows())
        self.assertFalse(self.rows("SELECT * FROM handover"))
        self.assertFalse(self.board.get(job.card)["starts"])

    def test_delay_in_admission_rechecks_meter_age(self):
        job = self.step()
        old = delivery.launch
        def delay(*args):
            self.board.time = T+91
            return old(*args)
        with patch.object(delivery, "launch", delay):
            self.assertEqual(self.status(route="send"), ["stale"])
        self.assertFalse(self.rows())
        self.assertFalse(self.board.get(job.card)["starts"])

    def test_manual_pause_and_safe_rollback(self):
        job = self.step()
        self.event(route="write")
        before = self.rows()
        paused = self.runner.state / "paused"
        paused.touch()
        self.runner.suspend(True)
        self.assertEqual(self.status(T+600), ["suspended"])
        self.assertEqual(self.rows(), before)
        self.assertTrue(paused.exists())
        self.board.runner().suspend(False)
        self.assertEqual(self.status(T+601), ["suspended"])
        self.runner = self.board.runner()
        self.assertEqual(self.status(T+601), ["paused"])
        paused.unlink()
        self.assertEqual(self.status(T+602), ["unknown"])
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.rows("SELECT result FROM delivery_outcome"), [("accepted",)])
        self.assertEqual(len(self.board.get(job.card)["starts"]), 1)

    def test_shutdown_fences_inflight_draft(self):
        job = self.step()
        original = delivery.launch
        def suspend(*args):
            self.board.runner().suspend(True)
            return original(*args)
        with patch.object(delivery, "launch", suspend):
            self.assertEqual(self.status(route="write"), ["suspended"])
        self.assertFalse(self.board.get(job.card)["starts"])
        self.assertFalse(self.rows())
        self.assertFalse(self.rows("SELECT * FROM handover"))

    def test_legacy_accepted_never_resubmitted(self):
        job = self.step()
        key = job.chat, job.card, job.source
        args = self.runner.config, self.runner.state
        ticket = delivery.action(*args, "status", key, T, interactive=False, execute=None,
                                 assign=True)
        sent = delivery.action(*args, "send", key, T, interactive=True,
                               execute=lambda *_: "accepted", assign=True,
                               snapshot=ticket.split()[1])
        self.assertEqual(sent, "deliver")
        self.assertEqual(self.status(T+600), ["recorded"])
        self.assertFalse(self.rows())
        self.assertFalse(self.board.get(job.card)["starts"])

    def race(self, pairs, frame=None, prior=0, prior_starts=None):
        if prior_starts is None:
            prior_starts = prior
        ctx = mp.get_context("spawn")
        barrier, queue = ctx.Barrier(len(pairs)), ctx.Queue()
        children = [ctx.Process(target=contender, args=(self.board.path, job.card, route,
                                                       barrier, queue, frame or reading()))
                    for job, route in pairs]
        try:
            for proc in children:
                proc.start()
            for proc in children:
                proc.join(timeout=30)
                self.assertEqual(proc.exitcode, 0)
            results = [queue.get(timeout=5)[0] for _ in pairs]
        finally:
            for proc in children:
                if proc.is_alive():
                    proc.terminate()
                    proc.join()
            queue.close()
        self.assertEqual(results.count("started"), 1, results)
        self.assertEqual(len(self.rows()), prior+1)
        self.assertEqual(sum(len(self.board.get(card)["starts"])
                             for card in {j.card for j, _ in pairs}), prior_starts+1)
        return results

    def test_three_routes_one_last_slot(self):
        pairs = [(self.step(i), route) for i, route in enumerate(("send", "write", "scheduled"))]
        self.assertEqual(self.race(pairs).count("window"), 2)

    def test_three_routes_one_step(self):
        job = self.step()
        results = self.race([(job, route) for route in ("send", "write", "scheduled")])
        self.assertIn("started", results)
        self.assertLessEqual(len(self.rows("SELECT * FROM handover")), 1)

    def test_conflict_requires_newer_observation(self):
        self.event()
        self.step()
        self.assertEqual(self.status(remaining=(5000, 0)), ["out-of-order"])
        self.assertEqual(self.status(), ["out-of-order"])
        self.assertEqual(self.status(T+1), ["exhausted"])
        self.assertEqual(self.status(T+2, recovered=(False, True)), ["started"])

    def test_forecast_worsens_after_lock_but_before_launch(self):
        job = self.step()
        orig = delivery.launch
        def costly(*args):
            self.board.time += 1
            with self.runner.transaction() as db:
                budget.observe(db, self.board.time, reading(self.board.time, personal=(300, 2400)))
            return orig(*args)
        with patch.object(delivery, "launch", costly):
            self.assertEqual(self.status(route="write"), ["meter-changed"])
        self.assertFalse(self.rows())
        self.assertFalse(self.board.get(job.card)["starts"])

    def test_return_to_original_worker_requires_fresh_read(self):
        job = self.step()
        def returned():
            with self.board.edit(job.card) as data:
                data["next"] = asdict(replace(job, worker=uid(205), chat=uid(15), revision="r2"))
            with self.board.edit(job.card) as data:
                data["next"] = asdict(replace(job, revision="r3"))
            return [job]
        with patch.object(self.board, "open", returned):
            self.assertEqual(self.status(route="send"), ["changed"])
        self.assertFalse(self.rows())
        self.assertEqual(self.status(T+1, route="write"), ["started"])
        self.assertEqual(self.rows("SELECT revision,chat FROM budget_step"), [("r3", job.chat)])

    def test_lost_clock_cannot_create_new_window(self):
        self.step()
        self.status()
        with self.runner.transaction() as db:
            db.execute("DELETE FROM budget_clock")
        with self.assertRaisesRegex(Hold, "missing-clock"):
            self.board.runner()

    def test_ledger_keeps_same_chat_busy_across_routes(self):
        self.step()
        self.step(1, chat=item().chat)
        self.assertEqual(self.status(route="send"), ["started", "in-flight"])
        self.assertEqual(self.status(T+1200), ["unknown", "in-flight"])

    def test_explicit_permission_is_required_even_after_valid_data(self):
        for flag in ("omitted", None, False, 0, 1, "true", {}):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as root:
                b = Board(root)
                b.runner().signal("scheduled", reading())
                b.time += 1
                b.add(item())
                args = asdict(reading(b.time))
                if flag == "omitted":
                    del args["allowed"]
                else:
                    args["allowed"] = flag
                blocked = b.runner().signal("send", budget.Meter(**args))[0].status
                self.assertIn(blocked, ("permission-unknown", "invalid", "blocked"))
                b.runner().signal("write", None)
                b.runner().signal("scheduled", budget.PermissionOnly(True))
                self.assertEqual(len(b.get(item().card)["starts"]), 0)
                with b.runner().transaction() as db:
                    self.assertFalse(db.execute("SELECT * FROM budget_step").fetchall())
                b.time += 1
                self.assertEqual(b.runner().signal("write", reading(b.time))[0].status,
                                 "started")

    def test_missing_counters_need_independent_current_permission(self):
        self.event()
        self.step()
        for signal, expected in ((None, "permission-unknown"),
                                 (budget.PermissionOnly(False), "blocked"),
                                 (budget.PermissionOnly(1), "full-required")):
            self.assertEqual(self.runner.signal("send", signal)[0].status, expected)
        self.assertFalse(self.rows())
        self.board.time = T+30
        self.assertEqual(self.runner.signal("scheduled", budget.PermissionOnly(True))[0].status,
                         "full-required")
        self.assertFalse(self.rows())
        self.assertEqual(self.status(T+31), ["started"])

    def test_permission_lost_before_effect(self):
        job = self.step()
        orig = delivery.launch
        def withdraw(*args):
            with self.runner.transaction() as db:
                budget.observe(db, self.board.time, None)
            return orig(*args)
        with patch.object(delivery, "launch", withdraw):
            self.assertEqual(self.status(route="write"), ["permission-unknown"])
        self.assertFalse(self.rows())
        self.assertFalse(self.board.get(job.card)["starts"])

    def test_confirmed_boundary_survives_omission_restart_and_clock(self):
        for i in (0, 1):
            with self.subTest(axis=i), tempfile.TemporaryDirectory() as root:
                b = Board(root)
                axes = lambda a, z: (a, z) if i == 0 else (z, a)
                b.runner().signal("scheduled", reading(announced=axes(T+300, 0),
                                                      verified=axes(True, False)))
                b.add(item())
                def event(time, **patches):
                    fresh = Board(root, T+time)
                    return fresh.runner().signal("write", reading(T+time, **patches))[0].status
                self.assertEqual(event(100), "checkpoint")
                self.assertEqual(event(110, announced=axes(T+700, 0)), "checkpoint")
                self.assertEqual(event(300), "reset-unverified")
                self.assertEqual(event(301, recovered=axes(False, True)), "reset-unverified")
                self.assertEqual(event(302, allowed=False, recovered=axes(True, False)),
                                 "reset-unverified")
                self.assertFalse(b.get(item().card)["starts"])
                self.assertEqual(event(303, recovered=axes(True, False)), "started")

    def test_explicit_withdrawal_or_reschedule_recomputes(self):
        # t=100 leaves 7100 s in the short period: floor(3600*600/7100)=304.
        for at, width, wanted in ((0, 600, (304, 100)), (T+600, 500, (3600, 83)),
                                  (T+900, 600, (2700, 100))):
            with self.subTest(at=at), tempfile.TemporaryDirectory() as root:
                b = Board(root)
                notice = dict(announced=(T+300, 0), event=("A", ""), verified=(True, False))
                b.runner().signal("scheduled", reading(**notice))
                b.add(item())
                b.time = T+99
                self.assertEqual(b.runner().signal("write", reading(b.time))[0].status,
                                 "checkpoint")
                b.time = T+100
                correction = reading(b.time, replaces=(T+300, 0), announced=(at, 0),
                                     verified=(True, False), event=("A", ""))
                d = b.runner().signal("scheduled", correction)[0]
                if wanted[1] < 100:
                    # Even a valid change cannot spend the long limit too early.
                    self.assertEqual(d.status, "window")
                    self.assertFalse(b.get(item().card)["starts"])
                    continue
                self.assertEqual(d.status, "started")
                self.assertEqual(d.grant.end, b.time+width)
                self.assertEqual(d.grant.budget, wanted)
                b.runner().signal("send", correction)
                self.assertEqual(len(b.get(item().card)["starts"]), 1)

    def test_wrong_cancellation_cannot_erase_or_move_notice(self):
        self.event(announced=(T+300, 0), event=("A", ""), verified=(True, False))
        self.step()
        change = dict(replaces=(T+300, 0), event=("A", ""), verified=(True, False))
        for idx, diff in enumerate((
                dict(event=("B", "")), dict(verified=(False, False)),
                dict(replaces=(T+301, 0)), dict(replaces=(0, T+300), verified=(False, True)),
                dict(replaces=(0, 0), announced=(T+1000, 0)),
                dict(allowed=False), dict(announced=(T+10, 0))), start=100):
            self.assertEqual(self.status(T+idx, **{**change, **diff}), ["reset-change"])
            self.assertEqual(self.state()["pending"][0], dict(at=T+300, event="A"))
        self.assertEqual(self.status(T+120), ["checkpoint"])
        self.assertEqual(self.status(T+301, **change), ["reset-unverified"])
        self.assertFalse(self.rows())

    def test_revoking_one_announcement_does_not_cancel_another(self):
        self.event(announced=(T+300, T+330), event=("A", "B"), verified=(True, True))
        self.step()
        self.assertEqual(self.status(T+100, replaces=(T+300, 0), event=("A", ""),
                                     verified=(True, False)), ["checkpoint"])
        self.assertEqual(self.state()["pending"], [None, dict(at=T+330, event="B")])
        self.assertEqual(self.status(T+335, recovered=(True, False)), ["reset-unverified"])
        self.assertEqual(self.status(T+336, recovered=(False, True)), ["started"])

    def test_zero_and_cancel_are_independent(self):
        self.event(remaining=(0, 6000), announced=(T+300, 0), verified=(True, False))
        self.step()
        self.assertEqual(self.status(T+100, replaces=(T+300, 0), verified=(True, False)),
                         ["exhausted"])
        self.assertEqual(self.status(T+101, recovered=(True, False)), ["started"])

    def test_late_reset_notice_just_before_acceptance(self):
        self.step()
        old = delivery.launch
        def update(*args):
            self.board.time += 1
            with self.runner.transaction() as db:
                budget.observe(db, self.board.time, reading(self.board.time,
                               announced=(T+150, 0), verified=(True, False)))
            return old(*args)
        with patch.object(delivery, "launch", update):
            self.assertEqual(self.status(route="send"), ["meter-changed"])
        self.assertFalse(self.rows())
        self.assertEqual(self.status(T+2), ["checkpoint"])

    def test_continuation_across_all_routes(self):
        routes = ("send", "write", "scheduled")
        for first, later, reuse in product(routes, routes, (True, False)):
            with self.subTest(first=first, later=later, reuse=reuse), \
                    tempfile.TemporaryDirectory() as root:
                b = Board(root)
                job = item()
                b.add(job, more=True, reuse=reuse)
                self.assertEqual(b.runner().signal(first, reading())[0].status, "started")
                b.time += 240
                b.finish(job)
                second = b.current(job.card)
                self.assertEqual((job.key[:2], job.chat), (second.key[:2], second.chat))
                self.assertEqual(second.source == job.source, reuse)
                self.assertNotEqual(second.revision, job.revision)
                self.assertNotEqual(second.step, job.step)
                self.assertEqual(b.runner().signal(later, reading(b.time, remaining=(4850, 5900)))
                                 [0].status, "window")
                b = Board(root, T+600)
                ready = reading(b.time, remaining=(4850, 5900))
                self.assertEqual(b.runner().signal(later, ready)[0].status, "started")
                for other in routes:
                    b.runner().signal(other, ready)
                b.time += 240
                b.finish(second)
                record = b.get(job.card)
                self.assertEqual(record["result"], 24)
                self.assertEqual([x[0] for x in record["starts"]], ["sum", "double"])
                for offset, other in zip((1200, 1800, 2400), routes):
                    with b.edit(job.card) as data:
                        # Simulate a delayed old card with a different link/revision.
                        data["next"] = asdict(replace(second, source=uid(915), revision="r3"))
                    b = Board(root, T+offset)
                    self.assertEqual(b.runner().signal(other, reading(b.time))[0].status, "done")
                self.assertEqual(len(b.get(job.card)["starts"]), 2)
                with b.runner().transaction() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM budget_step").fetchone()[0], 2)
                    sent = db.execute("SELECT source, result FROM handover JOIN delivery_outcome "
                                      "USING(recipient,card,source) ORDER BY sent").fetchall()
                    self.assertEqual(len(sent), (first != "scheduled") + (later != "scheduled"))
                    if sent:
                        source = second.source if first == "scheduled" else job.source
                        self.assertEqual(sent[0], (source, "accepted"))
                    if len(sent) == 2 and reuse:
                        self.assertTrue(sent[1][0].startswith("window:" + job.source + ":"))

    def test_old_proof_with_wrong_attempt_cannot_authorize_continuation(self):
        job = item()
        self.board.add(job, more=True, reuse=True)
        self.event(route="write")
        self.board.time = T+240
        self.board.finish(job)
        good = self.board.fact(job.key)
        lookup = self.board.fact
        for wrong in ("unknown", replace(good, submitted=T-1),
                      replace(good, receipt=(job.chat, job.card, uid(913), T)),
                      replace(good, origin="scheduled"), replace(good, actual=(1, 1)),
                      replace(good, task=replace(job, worker=uid(205)))):
            with patch.object(self.board, "fact", lambda key: wrong if key == job.key
                              else lookup(key)):
                self.assertIn(self.status(T+600, "send")[0], ("recorded", "unknown"))
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(len(self.board.get(job.card)["starts"]), 1)

    def test_unknown_receipt_needs_positive_evidence(self):
        job = item()
        self.board.add(job, more=True, reuse=True)
        self.board.mode = "lost"
        self.assertEqual(self.status(route="send"), ["unknown"])
        self.board.mode = "normal"
        # Even an edited Next across a restart cannot prove the first outcome.
        with self.board.edit(job.card) as data:
            data["next"] = asdict(replace(job, step="double", revision="r2"))
        self.runner = self.board.runner()
        self.assertEqual(self.status(T+600, "scheduled"), ["unknown"])
        self.assertEqual(len(self.board.get(job.card)["starts"]), 1)
        self.board.finish(job)
        self.assertEqual(self.status(T+601, "write", remaining=(4850, 5900)), ["started"])
        self.assertEqual(len(self.board.get(job.card)["starts"]), 2)
        self.assertEqual(self.rows("SELECT result FROM delivery_outcome ORDER BY first_attempt"),
                         [("uncertain",), ("accepted",)])

    def test_new_identity_needs_both_step_and_current_card(self):
        job = item()
        self.board.add(job, more=True, reuse=True)
        self.event(route="write")
        self.board.time = T+240
        self.board.finish(job)
        with self.board.edit(job.card) as data:
            data["next"]["revision"] = "r1"
        self.assertEqual(self.status(T+600), ["recorded"])
        with self.board.edit(job.card) as data:
            data["next"].update(revision="r3", worker=uid(201), chat=uid(11))
        self.assertEqual(self.status(T+601, "write"), ["started"])
        starts = self.board.get(job.card)["starts"]
        self.assertEqual([r[2] for r in starts], [uid(10), uid(11)])

    def test_legacy_or_forged_association_cannot_reuse_old_link(self):
        job = item()
        self.board.add(job, more=True, reuse=True)
        self.event(route="scheduled")
        self.board.time = T+240
        self.board.finish(job)
        # A non-budgeted receipt has the same card, chat, source and second.
        key = job.chat, job.card, job.source
        args = self.runner.config, self.runner.state
        ticket = delivery.action(*args, "status", key, T, interactive=False, execute=None,
                                 assign=True)
        delivery.action(*args, "send", key, T, interactive=True,
                        execute=lambda *_: "accepted", assign=True,
                        snapshot=ticket.split()[1])
        self.assertEqual(self.status(T+600), ["recorded"])
        self.assertEqual(len(self.board.get(job.card)["starts"]), 1)

    def test_busy_continuation_preserves_first_receipt_and_source(self):
        job = item()
        self.board.add(job, more=True, reuse=True)
        self.event(route="write")
        self.board.time = T+240
        self.board.finish(job)
        first = self.rows("SELECT * FROM delivery_outcome")
        self.board.mode = "busy"
        self.assertEqual(self.status(T+600, "write", remaining=(4850, 5900)), ["busy"])
        self.assertEqual(first, self.rows("SELECT * FROM delivery_outcome"))
        self.assertEqual(len(self.rows()), 1)
        self.board.mode = "normal"
        with patch.object(self.board, "start", wraps=self.board.start) as callback:
            self.assertEqual(self.status(T+600, "send", remaining=(4850, 5900)), ["started"])
            self.assertEqual(callback.call_args.args[0].source, job.source)
        self.assertEqual(len(self.rows()), 2)

    def test_lost_material_link_does_not_repeat_same_step(self):
        job = self.step()
        self.event(route="write")
        self.board.time = T+240
        self.board.finish(job)
        self.event(T+241)
        with self.runner.transaction() as db:
            db.execute("DELETE FROM handover")
            db.execute("DELETE FROM delivery_outcome")
        with self.board.edit(job.card) as data:
            data["history"] = []
            data["next"] = asdict(replace(job, revision="r5", source=uid(933)))
        self.assertEqual(self.status(T+600, "send"), ["already-reserved"])
        self.assertEqual(len(self.board.get(job.card)["starts"]), 1)

    def test_no_spend_when_receipt_evidence_disappears_before_accept(self):
        job = item()
        self.board.add(job, more=True, reuse=True)
        self.event(route="send")
        self.board.time = T+240
        self.board.finish(job)
        real = delivery.launch
        def lose_proof(*args):
            with self.board.edit(job.card) as data:
                data["history"] = []
            return real(*args)
        with patch.object(delivery, "launch", lose_proof):
            self.assertIn(self.status(T+600, "write")[0], ("unknown", "changed", "recorded"))
        self.assertEqual(len(self.board.get(job.card)["starts"]), 1)
        self.assertEqual(len(self.rows()), 1)

    def test_three_routes_one_continuation_same_link(self):
        first = item()
        self.board.add(first, more=True, reuse=True)
        self.event(route="write")
        self.board.time = T+240
        self.board.finish(first)
        second = self.board.current(first.card)
        self.race([(second, route) for route in ("send", "write", "scheduled")],
                  frame=reading(T+600, remaining=(4850, 5900)), prior=1)
        self.board.time = T+840
        self.board.finish(second)
        record = self.board.get(first.card)
        self.assertEqual(record["result"], 24)
        self.assertEqual([x[0] for x in record["starts"]], ["sum", "double"])
        self.assertEqual(record["history"][1]["task"]["source"], first.source)

    def test_legacy_journal_carries_forward_pending_boundary(self):
        self.event(announced=(T+300, 0), verified=(True, False))
        with self.runner.transaction() as db:
            state = budget.read(db)
            del state["pending"], state["permitted"]
            del state["notice"]
            self.assertNotIn("event", state["meter"])
            self.assertNotIn("replaces", state["meter"])
            budget.save(db, state)
        self.runner = self.board.runner()
        self.step()
        self.assertEqual(self.status(T+100), ["checkpoint"])
        self.assertEqual(self.status(T+301), ["reset-unverified"])
        self.assertEqual(self.status(T+302, recovered=(True, False)), ["started"])

    def test_reschedule_consumes_no_future_credit_or_extra_pot(self):
        job = self.step()
        self.step(1)
        self.board.only = job.card
        self.event(announced=(0, T+7200), verified=(False, True), event=("", "x"))
        self.board.only = item(1).card
        # The longer horizon cuts the second allocation; the first debit survives.
        self.assertEqual(self.status(T+1, replaces=(0, T+7200), announced=(0, T+20000),
                                     event=("", "x"), verified=(False, True)), ["window"])
        self.assertEqual(self.status(T+2), ["window"])
        self.assertEqual(self.state()["cycle"], 1)
        self.assertEqual(len(self.rows()), 1)

    def test_due_boundary_requires_fresh_own_axis_even_with_new_period(self):
        self.event(announced=(T+300, 0), verified=(True, False))
        self.step()
        new = dict(resets=(T+7500, T+28800))
        self.assertEqual(self.status(T+310, **new), ["period"])
        self.assertEqual(self.status(T+311, **new, recovered=(False, True)), ["period"])
        self.assertEqual(self.status(T+312, **new, recovered=(True, False)), ["started"])

    def test_notice_metadata_round_trip_for_older_reader(self):
        self.event(announced=(T+300, 0), event=("A", ""), verified=(True, False))
        self.event(T+50, announced=(T+450, 0), replaces=(T+300, 0),
                   event=("A", ""), verified=(True, False))
        state = self.state()
        self.assertEqual(set(state["meter"]), {
            "measured", "remaining", "resets", "through", "error", "external",
            "rate", "lag", "max_age", "interactive", "personal", "allowed",
            "recovered", "announced", "verified"})
        self.assertEqual(state["pending"][0], dict(at=T+450, event="A"))
        self.step()
        # A previous copy overwrote only the meter. Never infer recovery.
        with self.runner.transaction() as db:
            frame = asdict(reading(T+451))
            del frame["event"], frame["replaces"], frame["limits"]
            state["meter"] = frame
            budget.save(db, state)
        self.board.time = T+451
        self.assertEqual(self.runner.signal("write", budget.PermissionOnly(True))[0].status,
                         "reset-unverified")
        self.assertEqual(self.status(T+452, recovered=(True, False)), ["started"])

    def test_receipt_identity_survives_delayed_acceptance(self):
        job = item()
        self.board.add(job, more=True, reuse=True)
        old = delivery.launch
        def delayed(*args):
            self.board.time += 1
            return old(*args)
        with patch.object(delivery, "launch", delayed):
            self.assertEqual(self.status(route="send", remaining=(5000, 6900)), ["started"])
        self.board.time = T+241
        self.board.finish(job)
        proof = self.board.fact(job.key)
        self.assertEqual(proof.submitted, T+1)
        self.assertEqual(proof.receipt, (job.chat, job.card, job.source, T))
        self.assertEqual(self.status(T+600, "write", remaining=(4850, 6800)), ["started"])
        self.board.time = T+840
        self.board.finish(self.board.current(job.card))
        self.assertEqual(self.board.get(job.card)["result"], 24)

    def test_corrected_window_is_durable_before_the_next_attempt(self):
        # 2 changes x 3 instants x 2 queue states x 3 routes, after a restart.
        for move, when, empty, route in product((False, True), (240, 600, 601),
                                                (False, True), ("write", "send", "scheduled")):
            with self.subTest(move=move, at=when, empty=empty, route=route), \
                    tempfile.TemporaryDirectory() as root:
                b = Board(root)
                first = item()
                b.add(first)
                event = dict(verified=(False, True), event=("", "E"))
                initial = reading(announced=(0, T+1200), **event)
                first_grant = b.runner().signal(route, initial)[0].grant
                self.assertEqual((first_grant.end, first_grant.budget), (T+600, (300, 2400)))
                b.time = T+240
                b.finish(first)
                b = Board(root, T+when)
                if not empty:
                    for n in (1, 2, 3):
                        b.add(item(n))
                at = T+27000 if move else 0
                amend = reading(b.time, remaining=(4850, 5900), announced=(0, at),
                                replaces=(0, T+1200), **event)
                results = b.runner().signal(route, amend)
                if empty or when < 600:
                    self.assertEqual([x.status for x in results], [] if empty else ["window"]*3)
                    with b.runner().transaction() as db:
                        state = budget.read(db)
                        self.assertEqual(state["cycle"], 1)
                        self.assertEqual(state["window"]["budget"], [300, 106 if move else 100])
                        self.assertEqual(state["window"]["horizon"][1], 27000 if move else 28800)
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM budget_step").fetchone(),
                                         (1,))
                    self.assertFalse(any(d.grant for d in b.runner().signal("send", amend)))
                    b = Board(root, T+max(when, 600))
                    if empty:
                        for n in (1, 2, 3):
                            b.add(item(n))
                    if when < 600:
                        amend = reading(b.time, remaining=(4850, 5900))
                    results = b.runner().signal(route, amend)
                self.assertEqual([d.status for d in results], ["started", "window", "window"])
                grant = results[0].grant
                self.assertEqual(grant.slots, 1)
                self.assertEqual(grant.budget[1], 112 if move else 100)
                # Re-read the same amendment after re-opening SQLite.
                again = Board(root, b.time)
                self.assertFalse(any(d.grant for d in again.runner().signal("write", amend)))
                with again.runner().transaction() as db:
                    state = budget.read(db)
                    self.assertEqual(state["cycle"], 2)
                    self.assertEqual(state["window"]["carry"], [150, 6 if move else 0])
                    self.assertEqual(db.execute("SELECT COUNT(*),SUM(long) FROM budget_step")
                                     .fetchone(), (2, 200))
                self.assertEqual(sum(len(b.get(item(n).card)["starts"]) for n in range(4)), 2)

    def test_corrected_carry_uses_settled_cost_not_its_reservation(self):
        job = self.step()
        self.event(announced=(0, T+1200), verified=(False, True))
        self.board.time = T+240
        self.board.finish(job, (150, 80))
        # The meter already includes the actual 80. The old gross budget
        # after cancellation is 100; only 20 is available for carry.
        self.assertEqual(self.event(T+600, replaces=(0, T+1200), verified=(False, True),
                                    remaining=(4850, 5920)), [])
        self.step(1)
        self.runner = self.board.runner()
        result = self.event(T+601, remaining=(4850, 5920))
        self.assertEqual(result[0].status, "started")
        self.assertEqual(self.state()["window"]["carry"], [150, 20])

    def test_shorter_horizon_never_mints_credit_for_an_expired_window(self):
        job = self.step()
        self.event(announced=(0, T+27000), verified=(False, True))
        self.board.time = T+240
        self.board.finish(job)
        self.event(T+600, remaining=(4850, 5900), announced=(0, T+1200),
                   replaces=(0, T+27000), verified=(False, True))
        self.assertEqual(self.state()["window"]["budget"][1], 106)
        self.step(1)
        self.assertEqual(self.status(T+601, remaining=(4850, 5900)), ["started"])
        self.assertEqual(self.state()["window"]["carry"][1], 6)

    def test_denial_fences_partial_signals_and_old_positive_snapshot(self):
        for frame, cost in ((reading, (150, 100)), (weekly, (100,))):
            for full in (False, True):
                with self.subTest(frame=frame.__name__, full=full), \
                        tempfile.TemporaryDirectory() as root:
                    b = Board(root)
                    b.runner().signal("scheduled", frame())
                    b.add(item(cost=cost))
                    b.time = T+10
                    no = frame(b.time, allowed=False) if full else budget.PermissionOnly(False)
                    self.assertEqual(b.runner().signal("write", no)[0].status, "blocked")
                    for k, partial in enumerate((budget.PermissionOnly(True), None,
                                                  frame(T+9), frame(T+10),
                                                  budget.PermissionOnly(True)), start=11):
                        b = Board(root, T+k)
                        self.assertIsNone(b.runner().signal("send", partial)[0].grant)
                        with b.runner().transaction() as db:
                            self.assertEqual(budget.read(db)["denied_at"], T+10)
                            self.assertIsNone(db.execute("SELECT 1 FROM budget_step").fetchone())
                    b = Board(root, T+120)
                    self.assertIsNone(b.runner().signal("write", frame(T+16))[0].grant)
                    self.assertIsNone(b.runner().signal("send", budget.PermissionOnly(True))
                                      [0].grant)
                    self.assertEqual(b.runner().signal("scheduled", frame(b.time))[0].status,
                                     "started")
                    self.assertEqual(len(b.get(item().card)["starts"]), 1)

    def test_denial_during_reservation_needs_new_reading_after_restart(self):
        job = self.step()
        old = delivery.launch

        def revoke(*args):
            with self.runner.transaction() as db:
                budget.observe(db, self.board.time, budget.PermissionOnly(False))
            return old(*args)
        with patch.object(delivery, "launch", revoke):
            self.assertEqual(self.status(route="write"), ["full-required"])
        self.runner = self.board.runner()
        self.assertEqual(self.runner.signal("send", budget.PermissionOnly(True))[0].status,
                         "full-required")
        self.assertFalse(self.rows())
        self.assertFalse(self.board.get(job.card)["starts"])
        self.assertEqual(self.status(T+1), ["started"])

    def test_fresh_permission_does_not_unfreeze_an_exhausted_limit(self):
        self.step()
        self.assertEqual(self.status(remaining=(5000, 0)), ["exhausted"])
        self.runner.signal("write", budget.PermissionOnly(False))
        self.assertEqual(self.status(T+1, recovered=(True, False)), ["exhausted"])
        self.assertEqual(self.runner.signal("send", budget.PermissionOnly(True))[0].status,
                         "exhausted")
        self.assertFalse(self.rows())
        self.assertEqual(self.status(T+2, recovered=(False, True)), ["started"])

    def test_missing_one_counter_does_not_reclassify_an_account(self):
        self.event()
        self.step(cost=(100,))
        self.assertEqual(self.status(T+1, remaining=(5900,)), ["invalid"])
        self.board.time = T+2
        self.assertEqual(self.runner.signal("scheduled", weekly(T+2))[0].status,
                         "limits-changed")
        self.assertEqual(self.state()["limits"], list(budget.DUAL))
        self.assertEqual(self.status(T+3), ["invalid-step"])
        self.assertFalse(self.rows())

    def test_unknown_scope_rejects_even_complete_values(self):
        self.step()
        for k, limits in enumerate((None, (), ("weekly", "short"), ("other",),
                                    ("weekly", "weekly"))):
            self.assertEqual(self.status(T+k, limits=limits), ["limits-unknown"])
        self.assertFalse(self.rows())
        self.assertEqual(self.status(T+5), ["started"])
        self.assertEqual(self.status(T+6, limits=None), ["limits-unknown"])
        self.assertEqual(self.runner.signal("send", budget.PermissionOnly(True))[0].status,
                         "limits-unknown")

    def test_confirmed_weekly_only_uses_the_next_internal_window(self):
        for missed in (False, True):
            rows = replay(missed, one_limit=True)
            self.assertEqual(rows[0]["budget"], (100,))
            self.assertEqual(rows[2]["t"], 1200 if missed else 600)
            self.assertEqual((rows[-1]["value"], rows[-1]["starts"]), (24, 2))
        # Seven days remain. Four hundredths of a point fit in ten minutes.
        job = item(cost=(4,))
        self.board.add(job, more=True, reuse=True)
        for t, route, remaining, want in ((0, "send", 6000, "started"),
                                           (240, "scheduled", 5996, "window"),
                                           (600, "write", 5996, "started")):
            b = Board(self.board.path, T+t)
            if t == 240:
                b.finish(job)
            frame = weekly(b.time, remaining=(remaining,), resets=(T+604800,))
            result = b.runner().signal(route, frame)[0]
            self.assertEqual(result.status, want)
            if result.grant:
                self.assertEqual(result.grant.budget, (4,))
        b.time += 240
        b.finish(b.current(job.card))
        self.assertEqual(b.get(job.card)["result"], 24)
        self.assertEqual(self.state()["limits"], ["weekly"])
        self.assertEqual(self.rows("SELECT short,long FROM budget_step"), [(None, 4)]*2)

    def test_weekly_zero_and_permission_only_fallback(self):
        self.step(cost=(100,))
        self.runner.signal("scheduled", weekly(remaining=(0,)))
        self.board.time = T+1
        self.assertEqual(self.runner.signal("write", weekly(T+1))[0].status, "exhausted")
        self.assertEqual(self.runner.signal("send", budget.PermissionOnly(True))[0].status,
                         "exhausted")
        self.board.time = T+2
        self.assertEqual(self.runner.signal("write", weekly(T+2, recovered=(True,)))[0].status,
                         "started")
        self.assertEqual(self.state()["frozen"], [False])

    def test_weekly_fallback_needs_fresh_permission_and_bounded_cost(self):
        self.assertFalse(self.runner.signal("scheduled", weekly()))
        self.step(cost=(100,))
        self.board.time = T+15
        self.assertIsNone(self.runner.signal("write", None)[0].grant)
        ok = self.runner.signal("write", budget.PermissionOnly(True))[0]
        self.assertEqual(ok.status, "started")
        self.assertEqual(ok.grant.budget, (199,))
        self.board.time = T+91
        self.assertEqual(self.runner.signal("send", budget.PermissionOnly(True))[0].status,
                         "stale")

    def test_weekly_reset_amendment_has_no_placeholder_counter(self):
        self.assertFalse(self.runner.signal("scheduled", weekly(announced=(T+300,),
                                                               verified=(True,), event=("W",))))
        self.step(cost=(100,))
        self.board.time = T+100
        self.assertEqual(self.runner.signal("write", weekly(T+100))[0].status, "checkpoint")
        moved = weekly(T+101, announced=(T+900,), replaces=(T+300,),
                       verified=(True,), event=("W",))
        self.board.time = T+101
        self.assertEqual(self.runner.signal("send", moved)[0].status, "started")
        self.assertEqual(self.state()["pending"], [{"at": T+900, "event": "W"}])

    def test_three_routes_one_weekly_slot(self):
        pairs = [(self.step(i, cost=(100,)), route)
                 for i, route in enumerate(("send", "write", "scheduled"))]
        self.assertEqual(self.race(pairs, weekly()).count("window"), 2)
        self.assertEqual(self.rows("SELECT short,long FROM budget_step"), [(None, 100)])

    def test_bad_first_frame_cannot_erase_a_measured_zero(self):
        self.step(cost=(100,))
        invalid = weekly(remaining=(0,), through=(T+1,))
        self.assertEqual(self.runner.signal("send", invalid)[0].status, "invalid")
        self.board.time = T+1
        self.assertEqual(self.board.runner().signal("write", weekly(T+1))[0].status,
                         "exhausted")
        self.board.time = T+2
        recovered = weekly(T+2, recovered=(True,))
        self.assertEqual(self.board.runner().signal("scheduled", recovered)[0].status, "started")

    def test_full_snapshot_after_denial_reprices_both_limits(self):
        self.event()
        self.step()
        self.board.time = T+1
        self.runner.signal("write", budget.PermissionOnly(False))
        # Neither the cached prior balance nor a newly positive permission
        # can fund the job when either new lower bound is below its cost.
        self.assertEqual(self.status(T+2, remaining=(1549, 6000)), ["insufficient"])
        self.assertEqual(self.status(T+3, remaining=(5000, 1299)), ["insufficient"])
        self.assertFalse(self.rows())
        self.assertEqual(self.status(T+4), ["started"])

    def test_legacy_read_needs_trusted_layout_before_reuse(self):
        self.event()
        with self.runner.transaction() as db:
            state = budget.read(db)
            del state["limits"]
            budget.save(db, state)
        self.step()
        gate = self.board.runner()
        self.assertEqual(gate.signal("write", budget.PermissionOnly(True))[0].status,
                         "limits-unknown")
        self.board.time = T+1
        self.assertEqual(gate.signal("send", reading(T+1))[0].status, "started")

    def test_correction_survives_no_seat_and_another_signal(self):
        job = self.step()
        self.event(announced=(0, T+1200), verified=(False, True))
        self.board.time = T+240
        self.board.finish(job)
        self.step(1)
        self.runner = self.board.runner(seats=0)
        self.assertEqual(self.status(T+600, remaining=(4850, 5900), replaces=(0, T+1200),
                                     verified=(False, True)), ["no-seat"])
        self.assertEqual(self.state()["window"]["budget"], [300, 100])
        self.runner = self.board.runner()
        self.assertEqual(self.status(T+601, remaining=(4850, 5900)), ["started"])
        self.assertEqual(self.state()["window"]["carry"], [150, 0])

    def test_racing_amendment_on_boundary_does_not_duplicate_a_debit(self):
        job = self.step()
        self.event(announced=(0, T+1200), verified=(False, True))
        self.board.time = T+240
        self.board.finish(job)
        pairs = [(self.step(i+1), route)
                 for i, route in enumerate(("send", "write", "scheduled"))]
        frame = reading(T+600, remaining=(4850, 5900), verified=(False, True),
                        replaces=(0, T+1200))
        self.assertEqual(self.race(pairs, frame, prior=1, prior_starts=0).count("window"), 2)
        self.assertEqual(self.state()["window"]["budget"], [450, 100])
        self.assertEqual(self.rows("SELECT SUM(long) FROM budget_step"), [(200,)])

    def test_concurrent_amendment_after_busy_already_opened_the_window(self):
        first = self.step()
        self.event(announced=(0, T+1200), verified=(False, True))
        self.board.time = T+240
        self.board.finish(first)
        pairs = [(self.step(i+1), route)
                 for i, route in enumerate(("send", "write", "scheduled"))]
        self.board.only = pairs[0][0].card
        self.board.mode = "busy"
        self.assertEqual(self.status(T+600, remaining=(4850, 5900)), ["busy"])
        self.assertEqual(self.state()["window"]["carry"], [150, 2300])
        frame = reading(T+601, remaining=(4850, 5900), verified=(False, True),
                        replaces=(0, T+1200))
        self.assertEqual(self.race(pairs, frame, prior=1, prior_starts=0).count("window"), 2)
        self.assertEqual(self.state()["window"]["carry"], [150, 0])
        self.assertEqual(self.state()["window"]["budget"], [450, 100])
        self.assertEqual(self.rows("SELECT SUM(long) FROM budget_step"), [(200,)])


if __name__ == "__main__":
    unittest.main()
