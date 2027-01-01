"""Copy-only event adapter. No default source, model, clock, timer or transport.

The host supplies an existing board (including its Next and evidence), directory
and launch callback. The example uses only fictitious data. No CLI calls this.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3

from . import delivery
from . import window_budget as budget
from .window_budget import Hold


@dataclass(frozen=True)
class Step:
    card: str
    version: str
    step: str
    worker: str
    chat: str
    revision: str
    source: str
    cost: tuple
    seconds: int
    priority: int = 0

    @property
    def key(self):
        return self.card, self.version, self.step

    @property
    def route(self):
        return self.worker, self.chat, self.revision, self.source


@dataclass(frozen=True)
class Proof:
    task: Step
    finished: int
    actual: tuple
    origin: str = ""
    submitted: int | None = None
    receipt: tuple | None = None


@dataclass(frozen=True)
class Decision:
    task: object
    status: str
    grant: object = None


class Runner:
    """One external signal, one bounded scan of the existing open queue.

    board.open() exposes at most one current step per open card. board.current()
    re-reads assignment, session, version, revision and Next. board.fact(key)
    returns 'ready' only on positive evidence, otherwise a Proof or 'unknown'.
    board.start() is a conditional, idempotent accept on this exact revision.
    A transport receipt by itself cannot produce a Proof.
    """
    def __init__(self, state, config, board, clock, *, tick, seats):
        self.state, self.config = Path(state), config
        self.board, self.now = board, clock
        self.tick, self.seats = tick, seats
        delivery.validate(config)
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if (self.state.is_symlink() or self.state.stat().st_uid != os.getuid()
                or self.state.stat().st_mode & 0o077):
            raise PermissionError("expected private scratch directory")
        with self.transaction() as db:
            budget.init(db)
            self.generation = budget.read(db)["generation"]

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.state / "handover.sqlite", timeout=8)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def suspend(self, value):
        """Fence this adapter on the copy. Never touch the transport's pause."""
        if type(value) is not bool:
            raise ValueError("expected bool")
        with self.transaction() as db:
            state = budget.read(db)
            if state["generation"] != self.generation:
                raise Hold("superseded")
            if value != state["suspended"]:
                state["generation"] += 1
                state["suspended"] = value
                budget.save(db, state)
        # Re-open after either transition. Older event handlers stay fenced.

    def _active(self, state):
        if state["suspended"] or state["generation"] != self.generation:
            raise Hold("suspended")
        if (self.state / "paused").exists():
            raise Hold("paused")

    def _reconcile(self, db, now):
        """Only explicit matching evidence can replace an outstanding charge."""
        pending = db.execute("""SELECT card,version,step,worker,chat,revision,source,
            reserved,short,long,cycle FROM budget_step WHERE settled IS NULL""").fetchall()
        changed = []
        for row in pending:
            proof = self.board.fact(row[:3])
            if (isinstance(proof, Proof) and proof.task.key == row[:3]
                    and proof.task.route == row[3:7] and budget._nat(proof.finished)
                    and row[7] <= proof.finished <= now
                    and budget._vector(proof.actual, 1 if row[8] is None else 2, budget.UNIT)):
                db.execute("""UPDATE budget_step SET settled=?,short=?,long=?
                    WHERE card=? AND version=? AND step=? AND settled IS NULL""",
                           (proof.finished, *budget.columns(proof.actual), *row[:3]))
                estimate = budget.amounts(row[8], row[9])
                if tuple(proof.actual) != estimate:
                    delta = tuple(a-b for a, b in zip(proof.actual, estimate))
                    changed.append(budget.DebitChange(row[10], proof.finished, delta))
        budget.changed_debits(db, changed)

    def _check(self, job):
        if self.board.current(job.card) != job:
            raise Hold("changed")
        fact = self.board.fact(job.key)
        if isinstance(fact, Proof) and fact.task.key == job.key:
            raise Hold("done")
        if fact != "ready":
            raise Hold("unknown")
        if job.chat not in self.config["channels"] or not all(
                type(x) is str and x.strip() for x in (*job.key, *job.route)):
            raise Hold("unverified")

    def _previous(self, db, job, key, prior):
        """Prove that a transport receipt belongs to a different finished step.

        Identity includes delivery evidence as well as a settled debit. Never
        infer it from a shared URL, a changed revision or proximity in time.
        """
        if not prior or prior[2] or prior[3] not in ("accepted", "uncertain", "started",
                                                     "unknown"):
            return False
        worker_chat, card, ref = key
        rows = db.execute("""SELECT version,step,worker,revision,settled,short,long,reserved
            FROM budget_step WHERE card=? AND chat=? AND source=? AND settled IS NOT NULL""",
                          (card, worker_chat, job.source))
        matches = []
        for version, step, worker, revision, finished, short, long, reserved in rows:
            old_key = (card, version, step)
            if ref != job.source and ref != "window:" + job.source + ":" + json.dumps(old_key[1:]):
                continue
            proof = self.board.fact(old_key)
            actual = budget.amounts(short, long)
            if not (isinstance(proof, Proof) and proof.task.key == old_key and
                    proof.task.route == (worker, worker_chat, revision, job.source) and
                    proof.origin in ("send", "write") and proof.finished == finished and
                    budget._nat(proof.submitted) and reserved <= proof.submitted <= finished and
                    budget._vector(proof.actual, len(actual), budget.UNIT) and
                    tuple(proof.actual) == actual):
                continue
            # The fake checkpoint carries the exact key of the durable attempt.
            # A delayed launch need not be in the same second as its reservation.
            if proof.receipt is not None:
                if proof.receipt != (*key, prior[0]):
                    continue
            elif not (proof.submitted == reserved == prior[0]):
                # Copy-v1 had no explicit reference. Require all its witnesses.
                continue
            matches.append((old_key, revision))
        return len(matches) == 1 and matches[0][0] != job.key and matches[0][1] != job.revision

    def _one(self, route, job):
        self._check(job)
        key = job.chat, job.card, job.source
        args = self.config, self.state
        # Both routes consult legacy attempts too. In particular a 'ready'
        # snapshot is not sufficient if a launch had an unknown outcome.
        def scope(db, receipt, prior):
            if self._previous(db, job, receipt, prior):
                return json.dumps(job.key[1:])
            return None

        def status(**mode):
            return delivery.action(*args, "status", key, self.now, interactive=False,
                                   execute=None, receipt_scope=scope, **mode)

        outcome = status(outcome=True)
        if outcome not in ("ready", "not_sent"):
            return Decision(job, "recorded" if outcome == "accepted" else "unknown")
        ticket = status(assign=True)
        if not ticket.startswith("ready "):
            return Decision(job, ticket.split()[0])
        grant = None
        predecessors = []
        attempt = None

        def authorize(db, receipt_key=None, first_attempt=None):
            nonlocal grant, attempt
            if receipt_key is not None:
                attempt = (*receipt_key, first_attempt)
            self._active(budget.read(db))
            self._check(job)
            now = self.now()
            self._reconcile(db, now)
            # Recheck every recipient and receipt for this material under the
            # same lock as the debit. A stale snapshot cannot authorize a retry.
            prefix = "window:" + job.source + ":"
            prior_keys = db.execute("""SELECT recipient,card,source FROM handover
                WHERE card=? AND (source=? OR substr(source,1,?)=?)""",
                                    (job.card, job.source, len(prefix), prefix)).fetchall()
            for receipt in prior_keys:
                prior = delivery.receipt_for(db, receipt)
                if prior[3] == "not_sent" and not prior[2]:
                    continue
                if not self._previous(db, job, receipt, prior):
                    raise Hold("recorded" if prior[3] == "accepted" else "unknown")
                predecessors.append((receipt, prior))
            grant = budget.reserve(db, now, job, self.tick, self.seats, self.generation)

        def start(target, _body):
            # The reservation has committed. A crash here leaves evidence
            # pending, never permission to start again. The copy adapter
            # rechecks just before its conditional commit to the fake board.
            try:
                with self.transaction() as db:
                    state = budget.read(db)
                    self._active(state)
                    self._check(job)
                    for key, evidence in predecessors:
                        if (delivery.receipt_for(db, key) != evidence or
                                not self._previous(db, job, key, evidence)):
                            raise Hold("unknown")
                    now = self.now()
                    if (target != job.chat or now < state["last"] or
                            now + job.seconds > grant.end or state["cycle"] != grant.cycle):
                        raise Hold("expired")
                    if state["reason"] or any(state["frozen"]):
                        raise Hold("meter-changed")
                    m = budget.effective(state)
                    outstanding, used, _ = budget._usage(db, m, grant.cycle)
                    w = state["window"]
                    budget.resize(w, m, m.usable(now, outstanding), used)
                    # Exclude only the charge that is about to be consumed.
                    other = tuple(x-y for x, y in zip(outstanding, job.cost))
                    net = m.usable(now, other)
                    if now + job.seconds > w["end"] or any(
                            net[i] < job.cost[i] or used[i] > w["budget"][i] for i in m.axes):
                        raise Hold("meter-changed")
                    # Serialize the *local* conditional accept with suspension.
                    # Never hold this transaction for remote work or completion.
                    return self.board.start(job, route, attempt)
            except Hold as exc:
                raise delivery.NotSubmitted(str(exc)) from exc

        try:
            if route == "scheduled":
                # Stand-in for a pre-model callback, not a notification.
                with self.transaction() as db:
                    authorize(db)
                if start(job.chat, None) != "accepted":
                    raise delivery.SubmissionUncertain()
                result = "deliver"
            else:
                result = delivery.action(
                    *args, route, key, self.now, interactive=True, execute=start,
                    assign=True, snapshot=ticket.split()[1], before_attempt=authorize,
                    receipt_scope=scope,
                    read_note=lambda: "Проверка шага на вымышленном примере.")
        except delivery.NotSubmitted as exc:
            result = str(exc)
        except (delivery.SubmissionUncertain, PermissionError, OSError):
            # Unknown receipt, including a lost reply after commit.
            return Decision(job, "unknown", grant)
        if grant is not None and result != "deliver":
            # Only a definitive pre-launch refusal gets its own debit back.
            with self.transaction() as db:
                db.execute("""DELETE FROM budget_step WHERE card=? AND version=? AND step=?
                    AND worker=? AND chat=? AND revision=? AND source=? AND cycle=?
                    AND settled IS NULL""", (*job.key, *job.route, grant.cycle))
                budget.changed_debits(db, [budget.DebitChange(grant.cycle)])
            return Decision(job, result)
        if result == "deliver":
            with self.transaction() as db:
                self._reconcile(db, self.now())
                row = db.execute("""SELECT settled FROM budget_step
                    WHERE card=? AND version=? AND step=?""", job.key).fetchone()
            result = "completed" if row and row[0] is not None else "started"
        return Decision(job, result, grant)

    def signal(self, route, sample):
        if route not in ("scheduled", "send", "write"):
            raise ValueError("unknown source of signal")
        try:
            with self.transaction() as db:
                state = budget.read(db)
                self._active(state)
                now = self.now()
                # A confirmed debit replaces the estimate before repricing.
                if budget._nat(now) and now >= state["last"]:
                    self._reconcile(db, now)
                error = budget.observe(db, now, sample)
            if error:
                return [Decision(None, error)]
            jobs = sorted(self.board.open(), key=lambda j: j.priority)
        except Hold as exc:
            return [Decision(None, str(exc))]
        decisions = []
        for job in jobs:
            try:
                decisions.append(self._one(route, job))
            except Hold as exc:
                decisions.append(Decision(job, str(exc)))
        return decisions
