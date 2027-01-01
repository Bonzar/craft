"""Deterministic offline fixture. Run python3 -IB tests/window_example.py."""
from contextlib import contextmanager
from dataclasses import asdict, replace
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lib.channel import delivery
from lib.channel.window_budget import Meter
from lib.channel.window_runner import Proof, Runner, Step

T = 1_000_000


def uid(n):
    return str(UUID(int=n))


DIRECTORY = dict(space=uid(1), guide=uid(2), board=uid(3), contacts=uid(4),
                 channels=[uid(i) for i in range(10, 20)])


def reading(at=T, **changes):
    base = Meter(at, (5000, 6000), (T+7200, T+28800), (at, at),
                 (100, 100), (200, 200), (100, 50), 120, 90,
                 (600, 500), (300, 300), allowed=True)
    return replace(base, **changes)


def item(n=0, **changes):
    base = Step(uid(100+n), "copy-1", "sum", uid(200+n), uid(10+n), "r1",
                uid(300+n), (150, 100), 240)
    return replace(base, **changes)


def unpack(d):
    return Step(**dict(d, cost=tuple(d["cost"])))


class Board:
    """One file per fake existing card. Atomic conditional writes on a copy."""
    def __init__(self, path, now=T, only=None):
        self.path, self.time, self.only = Path(path), now, only
        self.path.mkdir(exist_ok=True, mode=0o700)
        self.mode = "normal"

    def runner(self, tick=600, seats=3):
        return Runner(self.path / "state", DIRECTORY, self, lambda: self.time,
                      tick=tick, seats=seats)

    def path_for(self, card):
        delivery.craft_id(card)
        return self.path / (card + ".json")

    def get(self, card):
        return json.loads(self.path_for(card).read_text())

    @contextmanager
    def edit(self, card):
        dest = self.path_for(card)
        with dest.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            value = self.get(card) if dest.exists() else {}
            yield value
            temp = dest.with_suffix(".tmp")
            temp.write_text(json.dumps(value, sort_keys=True))
            os.replace(temp, dest)

    def add(self, task, more=False, reuse=False):
        with self.edit(task.card) as data:
            assert not data
            data.update(next=asdict(task), more=more, reuse=reuse, active=None, history=[],
                        starts=[], result=None)

    def current(self, card):
        work = self.get(card)["next"]
        return unpack(work) if work else None

    def open(self):
        for path in sorted(self.path.glob("*.json")):
            if self.only is None or self.only == path.stem:
                task = self.current(path.stem)
                if task:
                    yield task

    def fact(self, key):
        data = self.get(key[0])
        for index, receipt in enumerate(data["history"]):
            task = unpack(receipt["task"])
            if key == task.key:
                proof = Proof(task, receipt["finished"], tuple(receipt["actual"]))
                if index < len(data["starts"]):
                    step, origin, chat, submitted = data["starts"][index]
                    if (step, chat) == (task.step, task.chat):
                        ref = receipt.get("receipt")
                        return replace(proof, origin=origin, submitted=submitted,
                                       receipt=tuple(ref) if ref is not None else None)
                return proof
        if data.get("ambiguous") or data["active"]:
            return "unknown"
        return "ready"

    def start(self, task, route, receipt=None):
        """Conditional accept only. Acknowledgement is not a saved result."""
        if self.mode == "busy":
            raise delivery.NotSubmitted("busy")
        with self.edit(task.card) as data:
            if (not data["next"] or unpack(data["next"]) != task or data["active"]
                    or data.get("ambiguous")
                    or any(unpack(h["task"]).key == task.key for h in data["history"])):
                raise delivery.NotSubmitted("changed")
            data["active"] = asdict(task)
            data["active_receipt"] = receipt
            data["starts"].append([task.step, route, task.chat, self.time])
        if self.mode == "lost":
            raise delivery.SubmissionUncertain()
        return "accepted"

    def finish(self, task, actual=None):
        """Stand-in for the worker checkpoint. Step two needs step one's result."""
        with self.edit(task.card) as data:
            assert unpack(data["active"]) == task
            value = 7 + 5 if task.step == "sum" else data["result"] * 2
            data["history"].append(dict(task=asdict(task), finished=self.time,
                                        actual=actual or task.cost, value=value,
                                        receipt=data.pop("active_receipt", None)))
            data["result"], data["active"] = value, None
            if data["next"] and unpack(data["next"]) == task:
                source = task.source if data.get("reuse") else uid(1000+UUID(task.card).int)
                following = replace(task, step="double", source=source, revision="r2")
                data["next"] = asdict(following) if data["more"] else None
                data["more"] = False


def replay(missed=False, emit=None):
    """No loop over empty time. Only input events can admit the saved Next."""
    with tempfile.TemporaryDirectory() as path:
        board = Board(path)
        first = item()
        board.add(first, more=True, reuse=True)
        delay = 1200 if missed else 600
        events = [(0, "write", (5000, 6000)), (240, "send", (4850, 5900)),
                  (delay, "scheduled", (4850, 5900)),
                  (delay, "write", (4850, 5900)), (delay+240, "send", (4700, 5800))]
        rows = []
        for elapsed, origin, left in events:
            # Restart the adapter. Nothing in RAM identifies the following step.
            board = Board(path, T+elapsed)
            prior = board.get(first.card)
            if prior["active"]:
                task = unpack(prior["active"])
                if prior["starts"][-1][-1] + task.seconds <= board.time:
                    board.finish(task)
            result = board.runner().signal(origin, reading(board.time, remaining=left))
            d = result[0] if result else None
            record = board.get(first.card)
            row = dict(t=elapsed, path=origin, state=d.status if d else "empty",
                       next=(record["next"] or {}).get("step"), value=record["result"],
                       starts=len(record["starts"]),
                       budget=d.grant.budget if d and d.grant else None)
            rows.append(row)
            if emit:
                emit(json.dumps(row, sort_keys=True))
        assert [x["state"] for x in rows] == ["started", "window", "started",
                                               "unknown", "empty"]
        assert rows[0]["budget"] == (300, 100)
        assert missed or rows[2]["budget"] == (450, 100)
        assert [(a[0], a[2], a[3]) for a in record["starts"]] == [
            ("sum", first.chat, T), ("double", first.chat, T+delay)]
        assert record["result"] == 24 and record["next"] is None
        assert {event["task"]["source"] for event in record["history"]} == {first.source}
        return rows


if __name__ == "__main__":
    for skip in (False, True):
        replay(skip, print)
