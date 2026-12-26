"""Offline TEST contract for a dedicated control process. No live adapter."""
from dataclasses import dataclass
from typing import Literal, Protocol

from hosted import check, identifier
from manager import callback, revision
from recovery import Controller


@dataclass(frozen=True)
class Assignment:
    job: Literal["manifest", "followup"]
    nonce: str
    revision: str
    deadline: float


@dataclass(frozen=True)
class Observation:
    # Trusted transport envelope. Only body may originate with the agent.
    thread: str
    turn: str
    method: Literal["turn/started", "ack", "turn/completed"]
    status: str
    body: dict[str, str]


@dataclass(frozen=True)
class Stop:
    operator: str


class Gateway(Protocol):
    """One isolated queue. Resolve authenticated principals out of band."""
    operator: str
    worker: str
    reviewer: str

    def receive(self) -> Observation | Stop: ...
    def verify(self, assignment: Assignment, thread: str, turn: str) -> bool: ...


class TestControl:
    """Control-side only. Never expose this object or its ledger to workers."""

    def __init__(self, ledger: Controller, gateway: Gateway):
        check(gateway is not None)
        self.operator = gateway.operator
        self.roles = {"worker": gateway.worker, "reviewer": gateway.reviewer}
        actors = [self.operator, *self.roles.values()]
        for actor in actors:
            identifier(actor)
        check(len(set(actors)) == 3)
        self.ledger = ledger
        self.gateway = gateway
        # Pin the roster across restarts. Never adopt legacy tickets.
        with ledger.db:
            ledger.db.execute("BEGIN IMMEDIATE")
            ledger.db.execute("""CREATE TABLE IF NOT EXISTS test_roster(
                id INTEGER PRIMARY KEY CHECK(id=1), operator TEXT, worker TEXT, reviewer TEXT)""")
            row = ledger.db.execute("SELECT operator,worker,reviewer FROM test_roster").fetchone()
            if row is None:
                check(not ledger.db.execute("SELECT 1 FROM tickets").fetchone())
                ledger.db.execute("INSERT INTO test_roster VALUES(1,?,?,?)", actors)
            else:
                check(list(row) == actors)

    @staticmethod
    def assignment(plan) -> Assignment:
        check(plan["action"] == "wait" and plan["revision"] == revision())
        return Assignment(plan["job"], plan["nonce"], plan["revision"], plan["deadline"])

    def reserve(self) -> Assignment:
        plan = self.ledger.next()
        check(plan["action"] == "dispatch" and plan["revision"] == revision())
        return self.assignment(self.ledger.reserve(self.roles[plan["role"]]))

    def poll(self):
        event = self.gateway.receive()
        if type(event) is Stop:
            check(event.operator == self.operator)
            self.ledger.stop()
            return
        check(type(event) is Observation)
        plan = self.ledger.next()
        task = self.assignment(plan)
        identifier(event.turn)
        check(not event.turn.startswith("native:"))
        check(event.thread == plan["identity"] == self.roles[plan["role"]])
        body = event.body
        check(type(body) is dict and all(type(v) is str for v in body.values()))
        correlation = dict(nonce=task.nonce, revision=task.revision)
        if event.method == "turn/started":
            check(event.status == "inProgress" and body == correlation)
            self.ledger.bind(task.nonce, event.turn)
            return
        check(event.turn == plan["turn"])
        if event.method == "ack":
            check(event.status == "inProgress" and body == correlation)
            self.ledger.ack(event.thread, event.turn, task.nonce)
            return
        check(event.method == "turn/completed" and event.status == "completed")
        check(plan["accepted"] and body.get("result") in ("ok", "error"))
        check(body == dict(correlation, result=body["result"]))
        if body["result"] == "ok":
            check(self.gateway.verify(task, event.thread, event.turn) is True)
        # Controller rechecks stop, current ticket and lease inside BEGIN IMMEDIATE.
        observer = dict(threadId=event.thread, turnId=event.turn,
                        method=event.method, status=event.status)
        callback(self.ledger, "hosted", observer, body)
