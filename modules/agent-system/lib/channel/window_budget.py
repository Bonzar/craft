"""Window v1. Two independent counters, one subscription, one shared SQLite journal.

Time is integral UTC seconds. Balances, rates per minute and step costs use
hundredths of a percentage point of the corresponding limit. No CLI, scheduler,
network, identities or account changes here. All inputs come from the host.
"""
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, ROUND_CEILING
import json
from typing import NamedTuple

BOTH = range(2)
ZERO = (0, 0)
UNIT = 10_000


def upper(percent):
    """Round estimated costs up, never round the available balance up."""
    n = Decimal(str(percent))
    if not n.is_finite() or not 0 <= n <= 100:
        raise ValueError("invalid cost")
    return int((100 * n).to_integral_value(rounding=ROUND_CEILING))


def _ceil(n, d):
    return -(-n // d)


def _nat(x):
    return type(x) is int and x >= 0


def _pair(v, high=None):
    return (isinstance(v, (list, tuple)) and len(v) == 2 and
            all(_nat(x) and (high is None or x <= high) for x in v))


def _two(f):
    return tuple(f(i) for i in BOTH)


class Hold(Exception):
    """A closed gate. No dispatch, new attempt or implicit retry."""


@dataclass(frozen=True)
class PermissionOnly:
    """A trusted current permission with missing counters, never a reset."""
    allowed: bool


@dataclass(frozen=True)
class Meter:
    measured: int                # original observation, NOT request/receipt time
    remaining: tuple
    resets: tuple                # actual period ends, short then long
    through: tuple               # which completed costs are included, per limit
    error: tuple                 # uncertainty due to metering / rounding
    external: tuple              # unreported commitments outside this journal
    rate: tuple                  # upper bound on other burn, per minute
    lag: int                     # accounting + stopping delay
    max_age: int                 # measured validity limit of that upper bound
    interactive: tuple           # protected foreground forecast
    personal: tuple              # protected high priority personal forecast
    allowed: bool | None = None  # absence is never consent
    # Only the trusted source may confirm recovery or a scoped future reset.
    recovered: tuple = (False, False)
    announced: tuple = ZERO
    verified: tuple = (False, False)
    event: tuple = ("", "")       # stable event reference, scoped to this axis
    replaces: tuple = ZERO       # previous instant for a trusted change

    def valid(self, now):
        return (_nat(self.measured) and self.measured <= now and
                all(_pair(v, UNIT) for v in (self.remaining, self.error, self.external,
                                              self.interactive, self.personal)) and
                _pair(self.rate) and _nat(self.lag) and _nat(self.max_age) and
                _pair(self.through) and max(self.through) <= self.measured and
                _pair(self.resets) and min(self.resets) > now and
                _pair(self.announced) and _pair(self.replaces) and
                isinstance(self.event, (tuple, list)) and len(self.event) == 2 and
                all(type(s) is str for s in self.event) and
                (self.allowed is None or type(self.allowed) is bool) and
                all(isinstance(v, (tuple, list)) and len(v) == 2 and
                    all(type(x) is bool for x in v) for v in (self.recovered, self.verified)))

    def horizon(self, i):
        if self.verified[i] and self.measured < self.announced[i] < self.resets[i]:
            return self.announced[i]
        return self.resets[i]

    def usable(self, now, outstanding):
        age = now - self.measured
        if age < 0 or age > self.max_age or any(self.horizon(i) <= now for i in BOTH):
            raise Hold("stale")
        if self.allowed is None:
            raise Hold("permission-unknown")
        if self.allowed is not True or min(self.remaining) <= 0:
            raise Hold("exhausted" if min(self.remaining) == 0 else "blocked")

        def net(i):
            protected = self.interactive[i] + self.personal[i]
            margin = self.error[i] + self.external[i] + outstanding[i] + protected
            margin += _ceil(self.rate[i] * (age + self.lag), 60)
            return max(0, self.remaining[i] - margin)
        return _two(net)


class Plan(NamedTuple):
    duration: int
    carry: tuple
    budget: tuple


def plan(available, horizon, carry, cost, seconds, tick):
    """Amount sufficient for one checkpoint, rounded to the next possible signal."""
    if not (_pair(available, UNIT) and _pair(horizon) and _pair(carry, UNIT)
            and _pair(cost, UNIT) and min(cost) > 0 and min(horizon) > 0
            and _nat(seconds) and seconds and _nat(tick) and tick):
        raise ValueError("invalid budget input")
    if any(cost[i] > available[i] for i in BOTH):
        raise Hold("insufficient")
    u = _two(lambda i: min(carry[i], available[i]))
    wait = _two(lambda i: 0 if cost[i] <= u[i] else
                _ceil(horizon[i] * (cost[i] - u[i]), available[i] - u[i]))
    width = min(min(horizon), _ceil(max(seconds, *wait), tick) * tick)
    if seconds > width:
        raise Hold("checkpoint")
    budget = _two(lambda i: u[i] + (available[i] - u[i]) * width // horizon[i])
    return Plan(width, u, budget)


# These are usage records, not a second work queue. No title, text or Next
# is copied here. At every signal the caller supplies the visible open work.
def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS budget_clock(
        id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS budget_step(
        card TEXT, version TEXT, step TEXT, worker TEXT NOT NULL, chat TEXT NOT NULL,
        revision TEXT NOT NULL, source TEXT NOT NULL, cycle INTEGER NOT NULL,
        reserved INTEGER NOT NULL, short INTEGER NOT NULL, long INTEGER NOT NULL,
        settled INTEGER, PRIMARY KEY(card,version,step)) WITHOUT ROWID""")
    if not db.execute("SELECT 1 FROM budget_clock").fetchone():
        if db.execute("SELECT 1 FROM budget_step").fetchone():
            raise Hold("missing-clock")
        save(db, dict(last=-1, meter=None, frozen=[False, False], cycle=0,
                      window=None, suspended=False, generation=0, barrier=-1, reason="missing"))


def read(db):
    return json.loads(db.execute("SELECT body FROM budget_clock WHERE id=1").fetchone()[0])


def save(db, st):
    db.execute("INSERT OR REPLACE INTO budget_clock VALUES(1,?)",
               (json.dumps(st, separators=(",", ":"), sort_keys=True),))


def _events(st):
    # Recover the last explicit boundary when opening a copy-v1 journal.
    if "pending" in st:
        return list(st["pending"])
    old = Meter(**st["meter"]) if st["meter"] else None
    return [dict(at=old.horizon(i), event=old.event[i]) if old and
            old.horizon(i) < old.resets[i] else None for i in BOTH]


def effective(st):
    """The latest raw frame is not authority to delete an earlier notice."""
    raw = Meter(**st["meter"])
    pending = _events(st)
    if any(p and p["at"] <= raw.measured for p in pending):
        # An older reader may have advanced the raw frame during rollback.
        raise Hold("reset-unverified")
    return replace(raw, announced=_two(lambda i: pending[i]["at"] if pending[i] else 0),
                   verified=_two(lambda i: pending[i] is not None),
                   allowed=raw.allowed if st.get("permitted") is True else
                   (False if raw.allowed is False else None))


def _transition(st, sample, now):
    """Prepare both axes together. A failed validation changes neither."""
    previous = Meter(**st["meter"]) if st["meter"] else None
    pending = _events(st)
    frozen = list(st["frozen"])
    closed = [False, False]
    stamp = sample.measured
    fresh = now - stamp <= sample.max_age and sample.allowed is True
    for i in BOTH:
        old = pending[i]
        at = sample.announced[i]
        confirmed = sample.verified[i]
        restored = fresh and sample.recovered[i] and sample.remaining[i] > 0
        changed = previous and sample.resets[i] != previous.resets[i]
        if changed and stamp < previous.resets[i] and not (
                old and stamp >= old["at"] and restored):
            raise Hold("period")
        if old and stamp >= old["at"]:
            # Neither a new date on its own nor the other axis can clear it.
            if not restored:
                raise Hold("reset-unverified")
            pending[i] = None
            closed[i] = True
        if changed:
            closed[i] = True
        if sample.replaces[i]:
            # A correction references the exact announced instant and event
            # on this axis in this period. Zero new date is explicit withdrawal.
            if (not fresh or not confirmed or changed or not old or
                    old["at"] != sample.replaces[i] or old["event"] != sample.event[i]
                    or stamp >= old["at"] or now >= old["at"] or
                    (at and not now < at < sample.resets[i])):
                raise Hold("reset-change")
            pending[i] = None
        if confirmed and stamp < at < sample.resets[i]:
            incoming = dict(at=at, event=sample.event[i])
            if pending[i] and pending[i] != incoming:
                raise Hold("reset-change")
            pending[i] = incoming
        if sample.remaining[i] == 0:
            frozen[i] = True
        elif restored:
            frozen[i] = False
    st["pending"], st["frozen"] = pending, frozen
    w = st["window"]
    if w:
        for i in BOTH:
            if closed[i]:
                w["end"] = min(w["end"], stamp)
                w["carry"][i] = w["budget"][i] = 0


def observe(db, now, sample):
    """Commit meter state independently of any later rejected attempt.

    None is not permission. Reuse an unexpired conservative bound only
    with a fresh PermissionOnly(True), never after a denied or invalid frame.
    """
    st = read(db)
    if not _nat(now) or now < st["last"]:
        return "clock"
    st["last"] = now
    prev = st["meter"]
    error = None
    st["permitted"] = (isinstance(sample, (Meter, PermissionOnly))
                       and sample.allowed is True)
    if sample is not None and not isinstance(sample, PermissionOnly):
        if not isinstance(sample, Meter) or not sample.valid(now):
            error = "invalid"
        else:
            data = json.loads(json.dumps(asdict(sample)))
            stamp = sample.measured
            # Keep the original Meter wire format readable in both directions.
            # The last event update is compared even if timestamps coincide.
            notice = [stamp, data.pop("event"), data.pop("replaces")]
            old_notice = st.get("notice")
            if not old_notice or not prev or old_notice[0] != prev["measured"]:
                old_notice = [stamp, ["", ""], [0, 0]]
            same = data == prev and notice == old_notice
            if stamp <= st["barrier"] or (prev and (stamp < prev["measured"] or
                    (stamp == prev["measured"] and not same))):
                error = "out-of-order"
            elif prev and any(sample.through[i] < prev["through"][i] for i in BOTH):
                error = "watermark"
            elif not same:
                try:
                    _transition(st, sample, now)
                except Hold as exc:
                    error = str(exc)
                else:
                    st["meter"] = data
                    st["notice"] = notice
                    st["reason"] = None
    if error:
        # Never let a malformed newer response silently reopen the last sample.
        st["reason"] = error
        # A conflicting observation cannot be resolved by replaying the
        # previously accepted value with its original timestamp.
        barrier = prev["measured"] if prev else -1
        if isinstance(sample, Meter) and _nat(sample.measured) and sample.measured <= now:
            barrier = max(barrier, sample.measured)
        st["barrier"] = max(st["barrier"], barrier)
        if (isinstance(sample, Meter) and _pair(sample.remaining, UNIT)
                and _nat(sample.measured) and (not prev or sample.measured >= prev["measured"])):
            for i in BOTH:
                if sample.remaining[i] == 0:
                    st["frozen"][i] = True
    if st["meter"] and not st["reason"]:
        if any(st["frozen"]):
            error = "exhausted"
        else:
            try:
                effective(st).usable(now, ZERO)
            except Hold as exc:
                error = str(exc)
    save(db, st)
    if isinstance(sample, PermissionOnly) and sample.allowed is False:
        return "blocked"
    return error or st["reason"]


def _usage(db, m, cycle):
    sums = db.execute("""SELECT
        coalesce(sum(CASE WHEN settled IS NULL OR settled > ? THEN short ELSE 0 END),0),
        coalesce(sum(CASE WHEN settled IS NULL OR settled > ? THEN long ELSE 0 END),0),
        coalesce(sum(CASE WHEN cycle=? THEN short ELSE 0 END),0),
        coalesce(sum(CASE WHEN cycle=? THEN long ELSE 0 END),0),
        count(*) FILTER(WHERE settled IS NULL)
        FROM budget_step""", (*m.through, cycle, cycle)).fetchone()
    return sums[:2], sums[2:4], sums[4]


def resize(w, m, available, used):
    # Re-evaluate the *same* gross window against both updated forecasts.
    # Add back this cycle's debit only for the gross budget calculation.
    w["end"] = min(w["end"], m.horizon(0), m.horizon(1))
    def cap(i):
        gross = min(UNIT, available[i] + used[i])
        u = min(gross, w["carry"][i])
        h = m.horizon(i) - w["start"]
        limit = u + (gross - u) * (w["end"] - w["start"]) // h
        # A shorter confirmed horizon can reallocate the current
        # balance. An ordinary reread cannot replenish this window.
        if h < w["horizon"][i]:
            w["horizon"][i] = h
            return limit
        return min(w["budget"][i], limit)
    w["budget"] = _two(cap)


class Admission(NamedTuple):
    start: int
    end: int
    budget: tuple
    left: tuple
    slots: int
    cycle: int
    generation: int


def reserve(db, now, task, tick, seats, generation):
    """Caller owns BEGIN IMMEDIATE; commit before the irreversible boundary."""
    if not (_pair(task.cost, UNIT) and min(task.cost) > 0 and
            _nat(task.seconds) and task.seconds and _nat(tick) and tick):
        raise Hold("invalid-step")
    st = read(db)
    if st["suspended"] or generation != st["generation"]:
        raise Hold("suspended")
    if not _nat(now) or st["last"] > now:
        raise Hold("clock")
    if st["reason"] or not st["meter"]:
        raise Hold(st["reason"] or "missing")
    if any(st["frozen"]):
        raise Hold("exhausted")
    if db.execute("SELECT 1 FROM budget_step WHERE card=? AND version=? AND step=?",
                  task.key).fetchone():
        raise Hold("already-reserved")
    if db.execute("SELECT 1 FROM budget_step WHERE settled IS NULL AND (chat=? OR card=?)",
                  (task.chat, task.card)).fetchone():
        raise Hold("in-flight")
    m = effective(st)
    outstanding, used, active = _usage(db, m, st["cycle"])
    if not _nat(seats) or seats <= active:
        raise Hold("no-seat")
    available = m.usable(now, outstanding)
    old = st["window"]
    if not old or now >= old["end"] or old["resets"] != list(m.resets):
        # Close only the last *real* window. Missed signals grant no extra pots.
        carry = _two(lambda i: max(0, old["budget"][i] - used[i]) if old and
                     old["resets"][i] == m.resets[i] and now >= old["end"] else 0)
        horizon = _two(lambda i: m.horizon(i) - now)
        p = plan(available, horizon, carry, task.cost, task.seconds, tick)
        st["cycle"] += 1
        st["window"] = w = dict(start=now, end=now + p.duration, resets=list(m.resets),
                                horizon=horizon, carry=p.carry, budget=p.budget)
        used = ZERO
    else:
        w = old
        resize(w, m, available, used)
    if now + task.seconds > w["end"]:
        raise Hold("checkpoint")
    left = _two(lambda i: min(available[i], max(0, w["budget"][i] - used[i])))
    slots = min(seats-active, *(left[i] // task.cost[i] for i in BOTH))
    if slots <= 0:
        raise Hold("window")
    st["last"] = now
    save(db, st)
    db.execute("INSERT INTO budget_step VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)",
               (*task.key, task.worker, task.chat, task.revision, task.source,
                st["cycle"], now, *task.cost))
    return Admission(w["start"], w["end"], tuple(w["budget"]),
                     _two(lambda i: left[i]-task.cost[i]), slots, st["cycle"], generation)
