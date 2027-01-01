"""Local window budget for one ordered trace. Integer UTC seconds, hundredths of a point.

Inputs are supplied by the caller. No I/O in the calculator, no jobs are executed.
The optional command line reads one JSON scenario from stdin and prints its estimates.
"""
from dataclasses import dataclass, fields, replace
from decimal import Decimal, ROUND_CEILING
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


class Hold(Exception):
    """No further capacity is available for this request."""


@dataclass(frozen=True)
class Meter:
    measured: int                # original observation, NOT request/receipt time
    remaining: tuple
    resets: tuple                # actual period ends, short then long
    through: tuple               # which completed costs are included, per limit
    error: tuple                 # uncertainty due to metering / rounding
    external: tuple              # unreported commitments outside this trace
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
        # Snapshot mutable JSON arrays before comparing two observations.
        for pair in fields(self):
            value = getattr(self, pair.name)
            if isinstance(value, list) and value:
                object.__setattr__(self, pair.name, tuple(value))
        if not self.known_limits():
            return
        for name, default in (("recovered", False), ("announced", 0), ("verified", False),
                               ("event", ""), ("replaces", 0)):
            if getattr(self, name) == ():
                object.__setattr__(self, name, (default,) * len(self.limits))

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


def _share(gross, carry, width, horizon):
    return carry + (gross - carry) * width // horizon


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
    budget = tuple(_share(available[i], u[i], width, horizon[i]) for i in axes)
    return Plan(width, u, budget)


@dataclass
class _Limit:
    """One numerical allocation for one quota in one real window."""
    cycle: int
    start: int
    end: int
    deadline: int
    through: int
    gross: int
    carry: int
    budget: int

    def reprice(self, incoming, deadline, *, open_now=False):
        shorter = deadline < self.deadline and open_now
        self.deadline = deadline if open_now else max(self.deadline, deadline)
        u = min(self.gross, incoming)
        cap = _share(self.gross, u, self.end - self.start, self.deadline - self.start)
        self.budget = cap if shorter else min(self.budget, cap)
        self.carry = min(u, self.budget)


@dataclass
class _Debit:
    step: int
    cycle: int
    reserved: int
    seconds: int
    cost: tuple
    state: str = "reserved"
    finished: int | None = None


class _Budget:
    """One local calculation. Requests are considered in the caller's priority order."""

    def __init__(self, *, tick, seats):
        if not _nat(tick) or not tick or not _nat(seats):
            raise ValueError("invalid interval or seat count")
        self.tick, self.seats = tick, seats
        self.now = self.barrier = self.denied_at = -1
        self.meter = None
        self.pending = ()
        self.frozen = set()
        self.cycle = 0
        self.window = []
        self.history = []
        self.debits = {}
        self.revised = False

    def _effective(self):
        m = self.meter
        if not m:
            raise Hold("missing")
        if self.denied_at >= 0:
            raise Hold("full-required")
        if self.frozen:
            raise Hold("exhausted")
        if any(p and p[0] <= self.now for p in self.pending):
            raise Hold("reset-unverified")
        return replace(m, announced=tuple(p[0] if p else 0 for p in self.pending),
                       verified=tuple(p is not None for p in self.pending))

    def _observe(self, m):
        if not m.known_limits():
            raise Hold("limits-unknown")
        if not m.valid(self.now):
            raise Hold("invalid")
        prev, stamp = self.meter, m.measured
        if prev and m.limits != prev.limits:
            raise Hold("limits-changed")
        if stamp <= self.barrier or (prev and (stamp < prev.measured or
                                               (stamp == prev.measured and m != prev))):
            raise Hold("out-of-order")
        if m == prev:
            return
        if prev and any(m.through[i] < prev.through[i] for i in m.axes):
            raise Hold("watermark")

        # Validate all axes before changing any effective horizon.
        pending = list(self.pending) if prev else [None for _ in m.axes]
        frozen, closed = set(self.frozen), set()
        fresh = (m.allowed is True and self.now - stamp <= m.max_age
                 and stamp > self.denied_at)
        for i, axis in enumerate(m.limits):
            old, at = pending[i], m.announced[i]
            passed = old and stamp >= old[0]
            restored = fresh and m.recovered[i] and m.remaining[i] > 0
            changed = prev and m.resets[i] != prev.resets[i]
            if changed and stamp < prev.resets[i] and not (passed and restored):
                raise Hold("period")
            if passed and not restored:
                raise Hold("reset-unverified")
            if passed or changed:
                pending[i] = None
                closed.add(i)
            if m.replaces[i]:
                if (not fresh or not m.verified[i] or changed or
                        old != (m.replaces[i], m.event[i]) or self.now >= old[0] or
                        (at and not self.now < at < m.resets[i])):
                    raise Hold("reset-change")
                pending[i] = None
            if m.verified[i] and stamp < at < m.resets[i]:
                incoming = (at, m.event[i])
                if pending[i] and pending[i] != incoming:
                    raise Hold("reset-change")
                pending[i] = incoming
            if m.remaining[i] == 0:
                frozen.add(axis)
            elif restored:
                frozen.discard(axis)

        self.pending, self.frozen, self.meter = pending, frozen, m
        if not prev:
            self.history = [[] for _ in m.axes]
        if fresh:
            self.denied_at = -1
        if closed and self.window:
            for w in self.window:
                w.end = min(w.end, stamp)
            for i in closed:
                self.history[i].clear()
                w = self.window[i]
                w.carry = w.budget = w.gross = 0

    def _usage(self):
        n = len(self.meter.limits)
        unseen, used, active = [0]*n, {}, 0
        for d in self.debits.values():
            if d.state == "refused":
                continue
            active += d.finished is None
            spent = used.setdefault(d.cycle, [0]*n)
            for i, cost in enumerate(d.cost):
                spent[i] += cost
                if d.finished is None or d.finished > self.meter.through[i]:
                    unseen[i] += cost
        return unseen, used, active

    def _resize(self, m, *, revised=False):
        if not self.window:
            return
        unseen, used, _ = self._usage()
        available = m.net(self.now, unseen)
        current = used.get(self.cycle, [0]*len(m.limits))
        end = min(self.window[0].end, *(m.horizon(i) for i in m.axes))
        for i, w in enumerate(self.window):
            deadline = m.horizon(i)
            incoming = w.carry
            if revised or deadline != w.deadline:
                incoming = 0
                for earlier in self.history[i]:
                    earlier.reprice(incoming, deadline)
                    spent = used[earlier.cycle][i] if earlier.cycle in used else 0
                    incoming = max(0, earlier.budget - spent)
            w.end = end
            w.gross = min(w.gross, available[i] + current[i])
            w.reprice(incoming, deadline, open_now=self.now < end)

    def _fact(self, ticket, step, state, *, actual=None, finished=None):
        """Apply one confirmed outcome to its exact attempt. Unknowns hold capacity."""
        if not _nat(ticket) or ticket not in self.debits:
            raise ValueError("unmatched ticket")
        d = self.debits[ticket]
        if not _nat(step) or step != d.step:
            raise ValueError("unmatched step")
        if state == "settled":
            if (not _nat(finished) or not d.reserved <= finished <= self.now or
                    not _vector(actual, len(d.cost), UNIT)):
                raise ValueError("invalid proof")
            if d.state == "settled" and (d.finished, d.cost) == (finished, tuple(actual)):
                return False
        elif (state not in ("unknown", "accepted", "refused") or
              actual is not None or finished is not None):
            raise ValueError("invalid outcome")
        elif d.state == state:
            return False
        if d.state in ("refused", "settled") or (d.state == "accepted" and state != "settled"):
            raise ValueError("conflicting proof")
        if state == "settled":
            # A later basis already excluded the estimate. Only its excess
            # can still be missing, and only before the coverage watermark.
            if d.cycle < self.cycle:
                for i, amount in enumerate(actual):
                    extra = max(0, amount - d.cost[i])
                    for w in [*self.history[i], self.window[i]]:
                        if w.cycle > d.cycle and w.through < finished:
                            w.gross = max(0, w.gross - extra)
            d.cost, d.finished = tuple(actual), finished
        d.state = state
        return d.cycle < self.cycle and state in ("refused", "settled")

    def _reserve(self, m, seats, *, step, cost, seconds):
        if (not _nat(step) or not step or not _nat(seconds) or not seconds or
                not _vector(cost, len(m.axes), UNIT) or min(cost) <= 0):
            raise ValueError("invalid step")
        for d in self.debits.values():
            if d.step == step and d.state != "refused":
                raise Hold("done" if d.finished is not None else "held")
        unseen, used, active = self._usage()
        if active >= seats:
            raise Hold("no-seat")
        available = m.usable(self.now, unseen)
        spent = used.get(self.cycle, [0]*len(m.axes))
        if not self.window or self.now >= self.window[0].end:
            # Only an actual allocation contributes carry, never a missed signal.
            carry = [max(0, w.budget - spent[i]) for i, w in enumerate(self.window)]
            horizon = tuple(m.horizon(i) - self.now for i in m.axes)
            p = plan(available, horizon, carry or [0]*len(m.axes), cost, seconds, self.tick)
            if any(cost[i] > p.budget[i] for i in m.axes):
                raise Hold("window")
            for i, w in enumerate(self.window):
                if w.gross:
                    self.history[i].append(w)
                else:
                    self.history[i].clear()
            self.cycle += 1
            self.window = [_Limit(self.cycle, self.now, self.now + p.duration, m.horizon(i),
                                  m.through[i], available[i], p.carry[i], p.budget[i])
                           for i in m.axes]
            spent = [0]*len(m.axes)
        if self.now + seconds > self.window[0].end:
            raise Hold("checkpoint")
        left = [min(available[i], max(0, w.budget - spent[i]))
                for i, w in enumerate(self.window)]
        slots = min(seats - active, *(left[i] // cost[i] for i in m.axes))
        if not slots:
            raise Hold("window")
        ticket = len(self.debits) + 1
        self.debits[ticket] = _Debit(step, self.cycle, self.now, seconds, tuple(cost))
        return {"status": "reserved", "ticket": ticket, "slots": slots}

    def _check(self, m, seats, ticket):
        """Would an unconsumed reservation still fit the revised window?"""
        if not _nat(ticket) or ticket not in self.debits:
            raise ValueError("unmatched ticket")
        d = self.debits[ticket]
        if d.state != "reserved" or d.cycle != self.cycle:
            return False
        unseen, used, active = self._usage()
        if active > seats:
            return False
        net = m.usable(self.now, tuple(x-y for x, y in zip(unseen, d.cost)))
        return (self.now + d.seconds <= self.window[0].end and
                all(net[i] >= d.cost[i] and used[self.cycle][i] <= w.budget
                    for i, w in enumerate(self.window)))

    def _reading(self, meter, permission):
        if meter is not None and permission is not None:
            raise ValueError("two permission sources")
        if meter is None:
            if permission is False:
                self.denied_at = self.now
                raise Hold("blocked")
            if permission is not True:
                raise Hold("permission-unknown")
            if self.barrier >= 0:
                raise Hold("full-required")
        else:
            if not isinstance(meter, dict):
                raise ValueError("invalid meter")
            raw = Meter(**meter)
            if raw.allowed is False:
                self.denied_at = self.now
            try:
                self._observe(raw)
            except Hold:
                # A conflict fences the old reading, even after a restart.
                if _nat(raw.measured) and raw.measured <= self.now:
                    self.barrier = max(self.barrier, raw.measured)
                if self.meter:
                    self.barrier = max(self.barrier, self.meter.measured)
                if (raw.known_limits() and _vector(raw.remaining, len(raw.limits), UNIT)
                        and _nat(raw.measured)
                        and (not self.meter or raw.measured >= self.meter.measured)):
                    self.frozen.update(k for k, v in zip(raw.limits, raw.remaining) if v == 0)
                raise
            self.barrier = -1
            if raw.allowed is not True:
                raise Hold("blocked" if raw.allowed is False else "permission-unknown")
        m = self._effective()
        m.usable(self.now, [0]*len(m.axes))
        return m

    def signal(self, *, now, meter=None, permission=None, facts=(), requests=(), check=(),
               seats=None):
        """Process evidence first, then the observation, then competing estimates."""
        if not _nat(now) or now < self.now:
            raise ValueError("out-of-order event")
        if not all(isinstance(v, (list, tuple)) for v in (facts, requests, check)):
            raise ValueError("invalid event")
        seats = self.seats if seats is None else seats
        if not _nat(seats) or seats > self.seats:
            raise ValueError("invalid signal capacity")
        self.now = now
        for fact in facts:
            self.revised |= self._fact(**fact)
        try:
            m = self._reading(meter, permission)
        except Hold as exc:
            # Never display an old spendable balance when an input is missing.
            return {"now": now, "status": str(exc), "cycle": self.cycle,
                    "decisions": [], "checks": [False]*len(check), "left": None}

        self._resize(m, revised=self.revised)
        self.revised = False
        decisions = []
        for request in requests:
            try:
                decisions.append(self._reserve(m, seats, **request))
            except Hold as exc:
                decisions.append({"status": str(exc)})
        unseen, used, active = self._usage()
        spent = used.get(self.cycle, [0]*len(m.axes))
        net = m.usable(self.now, unseen)
        live = bool(self.window and self.now < self.window[0].end)
        return {"now": now, "status": "calculated", "cycle": self.cycle,
                "decisions": decisions, "checks": [self._check(m, seats, t) for t in check],
                "active": active, "seats_free": max(0, seats-active),
                "spent": spent, "available": list(net),
                "end": self.window[0].end if self.window else None,
                "carry": [w.carry for w in self.window],
                "budget": [w.budget for w in self.window],
                "left": [min(net[i], max(0, w.budget - spent[i]))
                         for i, w in enumerate(self.window)] if live else None}


def calculate(*, tick, seats, events):
    """Replay the supplied facts from the beginning. Does not read or save state."""
    if not isinstance(events, list):
        raise ValueError("expected an event list")
    budget = _Budget(tick=tick, seats=seats)
    return [budget.signal(**event) for event in events]


def main():
    import json
    import sys

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate key")
        return obj

    try:
        scenario = json.load(sys.stdin, object_pairs_hook=unique)
        result = calculate(**scenario)
    except (TypeError, ValueError, RecursionError):
        print('{"status":"invalid-scenario"}', file=sys.stderr)
        return 2
    print(json.dumps(result, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
