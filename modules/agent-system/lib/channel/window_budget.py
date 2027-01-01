"""Window v1. One or two confirmed counters, one subscription, one shared SQLite journal.

Time is integral UTC seconds. Balances, rates per minute and step costs use
hundredths of a percentage point of the corresponding limit. No CLI, scheduler,
network, identities or account changes here. All inputs come from the host.
"""
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, ROUND_CEILING
import json
from typing import NamedTuple

WEEKLY = ("weekly",)
DUAL = ("short", "weekly")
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


def _vector(v, n, high=None):
    return (isinstance(v, (list, tuple)) and len(v) == n and
            all(_nat(x) and (high is None or x <= high) for x in v))


def columns(amounts):
    """The short debit is SQL NULL when only a weekly quota applies."""
    return (None, amounts[0]) if len(amounts) == 1 else tuple(amounts)


def amounts(short, weekly):
    return (weekly,) if short is None else (short, weekly)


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
    recovered: tuple = ()
    announced: tuple = ()
    verified: tuple = ()
    event: tuple = ()       # stable event reference, scoped to this axis
    replaces: tuple = ()    # previous instant for a trusted change
    # Declared by the trusted source, never inferred from counter cardinality.
    limits: tuple | None = None

    def __post_init__(self):
        if not self.known_limits():
            return
        for field, default in (("recovered", False), ("announced", 0), ("verified", False),
                               ("event", ""), ("replaces", 0)):
            if getattr(self, field) == ():
                object.__setattr__(self, field, (default,) * len(self.limits))

    def known_limits(self):
        return isinstance(self.limits, (tuple, list)) and tuple(self.limits) in (WEEKLY, DUAL)

    @property
    def axes(self):
        if not self.known_limits():
            raise Hold("limits-unknown")
        return range(len(self.limits))

    def valid(self, now):
        if not self.known_limits():
            return False
        n = len(self.limits)
        return (_nat(self.measured) and self.measured <= now and
                all(_vector(v, n, UNIT) for v in (self.remaining, self.error, self.external,
                                                  self.interactive, self.personal)) and
                _vector(self.rate, n) and _nat(self.lag) and _nat(self.max_age) and
                _vector(self.through, n) and max(self.through) <= self.measured and
                _vector(self.resets, n) and min(self.resets) > now and
                _vector(self.announced, n) and _vector(self.replaces, n) and
                isinstance(self.event, (tuple, list)) and len(self.event) == n and
                all(type(s) is str for s in self.event) and
                (self.allowed is None or type(self.allowed) is bool) and
                all(isinstance(v, (tuple, list)) and len(v) == n and
                    all(type(x) is bool for x in v) for v in (self.recovered, self.verified)))

    def horizon(self, i):
        if self.verified[i] and self.measured < self.announced[i] < self.resets[i]:
            return self.announced[i]
        return self.resets[i]

    def usable(self, now, outstanding):
        age = now - self.measured
        if age < 0 or age > self.max_age or any(self.horizon(i) <= now for i in self.axes):
            raise Hold("stale")
        if self.allowed is None:
            raise Hold("permission-unknown")
        if self.allowed is not True or min(self.remaining) <= 0:
            raise Hold("exhausted" if min(self.remaining) == 0 else "blocked")

        return self.net(now, outstanding)

    def net(self, now, outstanding):
        """Arithmetic only. Also used to reprice a window that cannot admit work."""
        age = now - self.measured
        if not _vector(outstanding, len(self.axes)):
            raise Hold("missing-coverage")

        def net(i):
            protected = self.interactive[i] + self.personal[i]
            margin = self.error[i] + self.external[i] + outstanding[i] + protected
            margin += _ceil(self.rate[i] * (age + self.lag), 60)
            return max(0, self.remaining[i] - margin)
        return tuple(net(i) for i in self.axes)


class Plan(NamedTuple):
    duration: int
    carry: tuple
    budget: tuple


def plan(available, horizon, carry, cost, seconds, tick):
    """Amount sufficient for one checkpoint, rounded to the next possible signal."""
    if not isinstance(available, (tuple, list)) or len(available) not in (1, 2):
        raise ValueError("invalid number of limits")
    n = len(available)
    axes = range(n)
    if not (_vector(available, n, UNIT) and _vector(horizon, n) and _vector(carry, n, UNIT)
            and _vector(cost, n, UNIT) and min(cost) > 0 and min(horizon) > 0
            and _nat(seconds) and seconds and _nat(tick) and tick):
        raise ValueError("invalid budget input")
    if any(cost[i] > available[i] for i in axes):
        raise Hold("insufficient")
    u = tuple(min(carry[i], available[i]) for i in axes)
    wait = tuple(0 if cost[i] <= u[i] else
                 _ceil(horizon[i] * (cost[i] - u[i]), available[i] - u[i]) for i in axes)
    width = min(min(horizon), _ceil(max(seconds, *wait), tick) * tick)
    if seconds > width:
        raise Hold("checkpoint")
    budget = tuple(u[i] + (available[i] - u[i]) * width // horizon[i] for i in axes)
    return Plan(width, u, budget)


# These are usage records, not a second work queue. No title, text or Next
# is copied here. At every signal the caller supplies the visible open work.
def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS budget_clock(
        id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS budget_step(
        card TEXT, version TEXT, step TEXT, worker TEXT NOT NULL, chat TEXT NOT NULL,
        revision TEXT NOT NULL, source TEXT NOT NULL, cycle INTEGER NOT NULL,
        reserved INTEGER NOT NULL, short INTEGER, long INTEGER NOT NULL,
        settled INTEGER, PRIMARY KEY(card,version,step)) WITHOUT ROWID""")
    # Only numerical facts for closed windows in the current quota periods.
    # Costs stay in budget_step, including late settlements and unknowns.
    db.execute("""CREATE TABLE IF NOT EXISTS budget_basis(
        axis INTEGER, cycle INTEGER, start INTEGER NOT NULL, width INTEGER NOT NULL,
        deadline INTEGER NOT NULL, gross INTEGER NOT NULL, cap INTEGER NOT NULL,
        through INTEGER NOT NULL, PRIMARY KEY(axis,cycle)) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS budget_by_cycle ON budget_step(cycle)")
    if not db.execute("SELECT 1 FROM budget_clock").fetchone():
        if db.execute("SELECT 1 FROM budget_step").fetchone():
            raise Hold("missing-clock")
        save(db, dict(last=-1, meter=None, limits=None, frozen=[], cycle=0,
                      window=None, suspended=False, generation=0, barrier=-1, reason="missing"))
    st = read(db)
    w = st["window"]
    if w and "basis" not in w:
        # Older journals lack the chain. Retain all debits, discard unproven
        # carry. Invert the rounded cap to bound the original gross from below.
        width = w["end"] - w["start"]
        w["basis"] = []
        w["through"] = [0] * len(w["horizon"])
        for i, h in enumerate(w["horizon"]):
            cap, u = w["budget"][i], w["carry"][i]
            floor = min(cap, u) + _ceil(max(0, cap - u) * h, width) if width > 0 else 0
            w["basis"].append(min(floor, UNIT))
            w["carry"][i] = 0
            w["budget"][i] = min(cap, w["basis"][i] * max(0, width) // h)
        save(db, st)


def read(db):
    return json.loads(db.execute("SELECT body FROM budget_clock WHERE id=1").fetchone()[0])


def save(db, st):
    db.execute("INSERT OR REPLACE INTO budget_clock VALUES(1,?)",
               (json.dumps(st, separators=(",", ":"), sort_keys=True),))


def _prior(st):
    """Previous copies only supported dual accounting. This decodes history,
    not authority to start a new step without a confirmed layout."""
    if not st["meter"]:
        return None
    data = dict(st["meter"])
    data["limits"] = st.get("limits") or DUAL
    return Meter(**data)


def _events(st, n):
    if "pending" in st:
        return list(st["pending"])
    old = _prior(st)
    return [dict(at=old.horizon(i), event=old.event[i]) if old and
            old.horizon(i) < old.resets[i] else None for i in range(n)]


def effective(st):
    """The latest raw frame is not authority to delete an earlier notice."""
    raw = _prior(st)
    if not raw or not st.get("limits"):
        raise Hold("limits-unknown")
    pending = _events(st, len(raw.axes))
    if any(p and p["at"] <= raw.measured for p in pending):
        raise Hold("reset-unverified")
    if st.get("denied_at") is not None and raw.allowed is not False:
        raise Hold("full-required")
    return replace(raw, announced=tuple(p["at"] if p else 0 for p in pending),
                   verified=tuple(p is not None for p in pending),
                   allowed=raw.allowed if st.get("permitted") is True else
                   (False if raw.allowed is False else None))


def _fresh_full(st, sample, now):
    return (sample.allowed is True and now - sample.measured <= sample.max_age
            and sample.measured > st.get("denied_at", -1))


def _transition(st, sample, now):
    """Prepare every active limit together. Failed validation changes none."""
    previous = _prior(st)
    n = len(sample.axes)
    pending = _events(st, n)
    frozen = list(st["frozen"]) or [axis in st.get("zero_before_meter", ())
                                   for axis in sample.limits]
    closed = [False] * n
    stamp = sample.measured
    fresh = _fresh_full(st, sample, now)
    for i in sample.axes:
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
        for i in sample.axes:
            if closed[i]:
                w["end"] = min(w["end"], stamp)
                w["basis"][i] = w["carry"][i] = w["budget"][i] = 0
    return closed


def _record(db, st, sample, now):
    if not isinstance(sample, Meter):
        return "invalid"
    if not sample.known_limits():
        return "limits-unknown"
    if not sample.valid(now):
        return "invalid"
    prev = st["meter"]
    n = len(sample.axes)
    data = json.loads(json.dumps(asdict(sample)))
    layout = data.pop("limits")
    # One journal, one confirmed layout. A missing counter cannot remove a
    # binding, a frozen limit or an unaccounted charge. No live plan migration.
    if prev and tuple(layout) != tuple(st.get("limits") or DUAL):
        return "limits-changed"
    if not prev and n == 1 and any(col[1] == "short" and col[3]
                                  for col in db.execute("PRAGMA table_info(budget_step)")):
        return "legacy-layout"
    stamp = sample.measured
    notice = [stamp, data.pop("event"), data.pop("replaces")]
    old_notice = st.get("notice")
    if not old_notice or not prev or old_notice[0] != prev["measured"]:
        old_notice = [stamp, [""] * n, [0] * n]
    same = data == prev and notice == old_notice
    if stamp <= st["barrier"] or (prev and (stamp < prev["measured"] or
            (stamp == prev["measured"] and not same))):
        return "out-of-order"
    if prev and any(sample.through[i] < prev["through"][i] for i in sample.axes):
        return "watermark"
    if same:
        return None
    try:
        closed = _transition(st, sample, now)
    except Hold as exc:
        return str(exc)
    for i in sample.axes:
        if closed[i]:
            db.execute("DELETE FROM budget_basis WHERE axis=?", (i,))
    st.update(limits=layout, meter=data, notice=notice, reason=None)
    st.pop("zero_before_meter", None)
    if _fresh_full(st, sample, now):
        st.pop("denied_at", None)
        # The correction and its effect on the preceding window MUST commit
        # together, even if the new queue is empty or the next debit rolls back.
        w = st["window"]
        if w:
            m = effective(st)
            changed = [i for i in m.axes if w["start"] + w["horizon"][i] != m.horizon(i)]
            if changed:
                for i in changed:
                    # An earlier date cannot enlarge a closed allocation, even
                    # after a second amendment or a late proof of actual cost.
                    db.execute("UPDATE budget_basis SET deadline=? WHERE axis=? AND deadline<?",
                               (m.horizon(i), i, m.horizon(i)))
                    w["carry"][i] = _inherited(db, st, i)
                outstanding, used, _ = _usage(db, m, st["cycle"])
                resize(w, m, m.net(now, outstanding), used, closed=now >= w["end"])
    return None


def observe(db, now, sample):
    """Commit meter state independently of any later rejected attempt.

    A denial survives restarts and a later permission-only signal. A full
    newer trusted reading is required before either route can spend again.
    """
    st = read(db)
    known = isinstance(sample, (Meter, PermissionOnly))
    denied = known and sample.allowed is False
    if denied:
        st["denied_at"] = max(st["last"], now if _nat(now) else st["last"])
        st["permitted"] = False
    if not _nat(now) or now < st["last"]:
        if denied:
            save(db, st)
        return "clock"
    st["last"] = now
    prev = st["meter"]
    st["permitted"] = known and sample.allowed is True
    error = None
    if sample is not None and not isinstance(sample, PermissionOnly):
        error = _record(db, st, sample, now)
    if error:
        # A conflicting observation cannot be resolved by replaying the
        # previously accepted value with its original timestamp.
        st["reason"] = error
        barrier = prev["measured"] if prev else -1
        if isinstance(sample, Meter) and _nat(sample.measured) and sample.measured <= now:
            barrier = max(barrier, sample.measured)
        st["barrier"] = max(st["barrier"], barrier)
        # Preserve evidence of exhaustion on the original scope even if
        # another part of the reading is invalid.
        if (isinstance(sample, Meter) and sample.known_limits()
                and _vector(sample.remaining, len(sample.axes), UNIT)
                and _nat(sample.measured) and (not prev or sample.measured >= prev["measured"])):
            zeros = {axis for axis, value in zip(sample.limits, sample.remaining) if value == 0}
            if prev:
                for i, axis in enumerate(st.get("limits") or DUAL):
                    if axis in zeros:
                        st["frozen"][i] = True
            elif zeros:
                st["zero_before_meter"] = sorted(zeros.union(st.get("zero_before_meter", ())))
    if st["meter"] and not st["reason"]:
        if any(st["frozen"]):
            error = "exhausted"
        else:
            try:
                m = effective(st)
                m.usable(now, (0,) * len(m.axes))
            except Hold as exc:
                error = str(exc)
    save(db, st)
    if isinstance(sample, PermissionOnly) and denied:
        return "blocked"
    return error or st["reason"]


def _usage(db, m, cycle):
    # The storage name "long" means weekly. In a one-limit journal the
    # short column is NULL and is deliberately absent from this calculation.
    fields = ("long",) if len(m.axes) == 1 else ("short", "long")
    outstanding = [f"coalesce(sum(CASE WHEN settled IS NULL OR settled > ? "
                   f"THEN {field} ELSE 0 END), 0)" for field in fields]
    charged = [f"coalesce(sum(CASE WHEN cycle=? THEN {field} ELSE 0 END), 0)"
               for field in fields]
    sums = ", ".join(outstanding + charged + ["count(*) FILTER(WHERE settled IS NULL)"])
    n = len(fields)
    row = db.execute("SELECT " + sums + " FROM budget_step",
                     tuple(m.through) + (cycle,) * n).fetchone()
    return row[:n], row[n:2*n], row[-1]


def _limit(gross, carry, width, horizon):
    u = min(carry, gross)
    return u + (gross - u) * width // horizon


def _inherited(db, st, i):
    """Fold real predecessors in order, never add a pot for a missing tick."""
    w = st["window"]
    charge = "long" if st["limits"][i] == "weekly" else "short"
    rows = db.execute(f"""SELECT b.cycle,b.gross,b.width,b.deadline-b.start,b.cap,
                                 coalesce(sum(s.{charge}),0)
        FROM budget_basis b LEFT JOIN budget_step s ON s.cycle=b.cycle
        WHERE b.axis=? GROUP BY b.axis,b.cycle ORDER BY b.cycle""", (i,))
    previous, carry = 0, 0
    for cycle, gross, width, horizon, cap, spent in rows:
        if cycle != previous + 1:
            carry = 0
        limit = min(cap, _limit(gross, carry, width, horizon))
        carry = max(0, limit - spent)
        previous = cycle
    return min(w["basis"][i], carry) if previous == st["cycle"] - 1 else 0


class DebitChange(NamedTuple):
    cycle: int
    finished: int = 0
    excess: tuple = ()


def changed_debits(db, changes):
    """Reconcile previous periods once, after all proofs in this transaction."""
    if not changes:
        return
    st = read(db)
    prior = [d for d in changes if d.cycle < st["cycle"]]
    if not prior:
        return
    w = st["window"]
    # Later opening balances already excluded the estimate. Deduct only
    # the excess, and only where the actual was not yet in the meter.
    # A cheaper step changes its original charge but cannot mint a larger
    # opening balance retrospectively. A refusal needs only the new sum.
    for debit in prior:
        for i, extra in enumerate(debit.excess):
            if extra > 0:
                db.execute("""UPDATE budget_basis SET gross=max(0,gross-?)
                    WHERE axis=? AND cycle>? AND through<?""",
                           (extra, i, debit.cycle, debit.finished))
                if w["through"][i] < debit.finished:
                    w["basis"][i] = max(0, w["basis"][i] - extra)
    for i, h in enumerate(w["horizon"]):
        u = _inherited(db, st, i)
        cap = _limit(w["basis"][i], u, w["end"] - w["start"], h)
        w["budget"][i] = min(w["budget"][i], cap)
        w["carry"][i] = min(w["budget"][i], u)
    save(db, st)


def resize(w, m, available, used, *, closed=False):
    """Update the original gross caps, never roll the debit into a new grant."""
    w["end"] = min(w["end"], *(m.horizon(i) for i in m.axes))

    def cap(i):
        gross = min(w["basis"][i], available[i] + used[i])
        w["basis"][i] = gross
        w["carry"][i] = min(gross, w["carry"][i])
        h = m.horizon(i) - w["start"]
        limit = _limit(gross, w["carry"][i], w["end"] - w["start"], h)
        # A shorter confirmed horizon can reallocate the *open* window.
        # A correction on or after its end can only reduce the carry.
        shorter = h < w["horizon"][i]
        w["horizon"][i] = h
        if shorter and not closed:
            return limit
        return min(w["budget"][i], limit)

    w["budget"] = tuple(cap(i) for i in m.axes)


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
    axes = m.axes
    if not (_vector(task.cost, len(axes), UNIT) and min(task.cost) > 0 and
            _nat(task.seconds) and task.seconds and _nat(tick) and tick):
        raise Hold("invalid-step")
    outstanding, used, active = _usage(db, m, st["cycle"])
    if not _nat(seats) or seats <= active:
        raise Hold("no-seat")
    available = m.usable(now, outstanding)
    old = st["window"]
    if not old or now >= old["end"] or old["resets"] != list(m.resets):
        # Close only the last *real* window. Missed signals grant no extra pots.
        carry = tuple(max(0, old["budget"][i] - used[i]) if old and
                      old["resets"][i] == m.resets[i] and now >= old["end"] else 0
                      for i in axes)
        horizon = tuple(m.horizon(i) - now for i in axes)
        p = plan(available, horizon, carry, task.cost, task.seconds, tick)
        if old:
            for i in axes:
                if old["basis"][i] and old["resets"][i] == m.resets[i]:
                    db.execute("INSERT INTO budget_basis VALUES(?,?,?,?,?,?,?,?)",
                               (i, st["cycle"], old["start"], old["end"] - old["start"],
                                old["start"] + old["horizon"][i], old["basis"][i],
                                old["budget"][i], old["through"][i]))
        st["cycle"] += 1
        st["window"] = w = dict(start=now, end=now + p.duration, resets=list(m.resets),
                                horizon=horizon, basis=available, through=m.through,
                                carry=p.carry, budget=p.budget)
        used = (0,) * len(axes)
    else:
        w = old
        resize(w, m, available, used)
    if now + task.seconds > w["end"]:
        raise Hold("checkpoint")
    left = tuple(min(available[i], max(0, w["budget"][i] - used[i])) for i in axes)
    slots = min(seats-active, *(left[i] // task.cost[i] for i in axes))
    if slots <= 0:
        raise Hold("window")
    st["last"] = now
    save(db, st)
    db.execute("INSERT INTO budget_step VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)",
               (*task.key, task.worker, task.chat, task.revision, task.source,
                st["cycle"], now, *columns(task.cost)))
    return Admission(w["start"], w["end"], tuple(w["budget"]),
                     tuple(left[i] - task.cost[i] for i in axes), slots, st["cycle"], generation)
