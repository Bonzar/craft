"""Local window budget for one ordered trace. Integer UTC seconds, hundredths of a point.

Inputs are supplied by the caller. No I/O in the calculator, no jobs are executed.
The optional command line reads one JSON scenario from stdin and prints its estimates.
"""
import json
from copy import deepcopy
from dataclasses import MISSING, dataclass, fields, replace
from decimal import Decimal, ROUND_CEILING
from typing import NamedTuple


WEEKLY = ("weekly",)
DUAL = ("short", "weekly")
UNIT = 10_000
PRIORITY = {'interactive': 0, 'personal': 1, 'ordinary': 2}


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


class InconsistentExhaustion(ValueError):
    """The affected quota or chronological order cannot be established."""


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

    def reserve(self, now, outstanding):
        """Amounts covered before considering this batch, separately per quota."""
        age = now - self.measured
        if not _vector(outstanding, len(self.axes)):
            raise Hold("missing-coverage")

        def protected_amount(i):
            protected = self.interactive[i] + self.personal[i]
            margin = self.error[i] + self.external[i] + outstanding[i] + protected
            margin += _ceil(self.rate[i] * (age + self.lag), 60)
            return margin
        return tuple(protected_amount(i) for i in self.axes)

    def net(self, now, outstanding):
        reserve = self.reserve(now, outstanding)
        return tuple(max(0, self.remaining[i] - reserve[i]) for i in self.axes)


METER_KEYS = {f.name for f in fields(Meter) if f.default is MISSING}


def _unknown(why, missing=()):
    """Expose the absent evidence even when a previous calculation was valid."""
    if missing:
        return sorted(missing)
    reason = {
        "limits-unknown": "limits", "limits-changed": "limits",
        "permission-unknown": "allowed", "blocked": "fresh-allowed-meter",
        "full-required": "fresh-allowed-meter", "invalid": "valid-meter",
        "missing": "meter", "stale": "fresh-meter", "out-of-order": "newer-meter",
        "watermark": "through", "period": "confirmed-period", "replayed": "newer-meter",
        "reset-change": "confirmed-event", "reset-unverified": "recovered",
        "exhausted": "recovered",
    }
    return [reason.get(why, "meter")]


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
        self.zero_limits = None
        self.observed = set()
        self.cycle = 0
        self.window = []
        self.history = []
        self.debits = {}
        self.revised = False
        self.missing = set()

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
            if restored:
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
        return {"status": "fits", "ticket": ticket}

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

    def _remember_zeros(self, meter):
        """A missing neighbor cannot erase a known zero. Only _observe can clear it."""
        raw = meter.get("limits")
        limits = tuple(raw) if isinstance(raw, (tuple, list)) else ()
        if self.frozen and limits and limits != self.zero_limits:
            raise InconsistentExhaustion
        values = meter.get("remaining")
        if values is None:
            return
        if not isinstance(values, (tuple, list)):
            raise InconsistentExhaustion
        if any(x is not None and type(x) is not int for x in values):
            raise InconsistentExhaustion
        if 0 not in values:
            return
        measured = meter.get("measured")
        if (limits not in (WEEKLY, DUAL) or len(values) != len(limits) or
                any(x is not None and not 0 <= x <= UNIT for x in values) or
                not _nat(measured) or measured > self.now or
                (self.meter and (limits != self.meter.limits or measured < self.meter.measured))):
            raise InconsistentExhaustion
        self.zero_limits = limits
        self.frozen.update(axis for axis, value in zip(limits, values) if value == 0)

    def _reading(self, meter, permission):
        self.missing.clear()
        if meter is not None and permission is not None:
            raise ValueError("two permission sources")
        if meter is None:
            if permission is False:
                self.denied_at = self.now
                raise Hold("blocked")
            if permission is not True:
                if self.meter is None:
                    self.missing.update(("meter", "allowed"))
                raise Hold("permission-unknown")
            if self.barrier >= 0:
                raise Hold("full-required")
        else:
            if not isinstance(meter, dict):
                raise ValueError("invalid meter")
            # Receipt time determines age, never the date of a known observation.
            stamp = meter.get("measured")
            dated = _nat(stamp) and stamp <= self.now
            boundary = stamp if dated else self.now
            if dated:
                # Match the entire input, not just its timestamp. A known older
                # duplicate cannot undo a later recovery, denial or fresh zero.
                sample = json.dumps(meter, sort_keys=True, allow_nan=False)
                if self.meter and stamp < self.meter.measured and sample in self.observed:
                    raise Hold("replayed")
                self.observed.add(sample)
            self._remember_zeros(meter)
            if meter.get("allowed") is False:
                self.denied_at = max(self.denied_at, boundary)
            self.missing.update(k for k in METER_KEYS if meter.get(k) is None)
            if self.missing:
                # An incomplete counter is not a permission-only signal.
                self.barrier = max(self.barrier, boundary)
                if meter.get("limits") is None:
                    self.missing.add("limits")
                if meter.get("allowed") is None:
                    self.missing.add("allowed")
                raise Hold("incomplete")
            raw = Meter(**meter)
            if raw.allowed is not None and type(raw.allowed) is not bool:
                self.missing.add("allowed")
            for key in ("measured", "lag", "max_age"):
                if not _nat(getattr(raw, key)):
                    self.missing.add(key)
            if raw.known_limits():
                for k in ("remaining", "resets", "through", "error", "external",
                          "rate", "interactive", "personal"):
                    if not _vector(getattr(raw, k), len(raw.limits)):
                        self.missing.add(k)
            try:
                self._observe(raw)
            except Hold:
                # A conflict fences the old reading, even after a restart.
                self.barrier = max(self.barrier, boundary)
                if self.meter:
                    self.barrier = max(self.barrier, self.meter.measured)
                raise
            self.barrier = -1
            if raw.allowed is not True:
                raise Hold("blocked" if raw.allowed is False else "permission-unknown")
        m = self._effective()
        m.usable(self.now, [0]*len(m.axes))
        return m

    def signal(self, *, now, meter=None, permission=None, facts=(), requests=(), check=(),
               seats=None, preview=False):
        """Price the latest facts and the candidates in one call, without side effects."""
        if not _nat(now) or now < self.now:
            raise ValueError("out-of-order event")
        if not all(isinstance(v, (list, tuple)) for v in (facts, requests, check)):
            raise ValueError("invalid event")
        seats = self.seats if seats is None else seats
        if not _nat(seats) or seats > self.seats or type(preview) is not bool:
            raise ValueError("invalid signal")
        self.now = now
        for fact in facts:
            self.revised |= self._fact(**fact)
        try:
            m = self._reading(meter, permission)
        except Hold as exc:
            # Unknown is distinct from a measured zero. Never predict a restart.
            return {"now": now, "status": str(exc), "cycle": self.cycle,
                    "unknown": _unknown(str(exc), self.missing),
                    "decisions": [], "checks": [False]*len(check), "left": None,
                    "window_seconds": None, "reserve_before": None, "available_before": None,
                    "parallel_limit": None, "budget": None, "launch_authorized": False}

        self._resize(m, revised=self.revised)
        self.revised = False
        # A proposed step has no durable charge. Keep all observed facts but discard
        # the preview's temporary allocation, even if the next input has no requests.
        sample = deepcopy(self) if preview else self
        return sample._estimate(m, seats, requests, check, preview)

    def _estimate(self, m, seats, requests, check, preview):
        unseen, used_before, active_before = self._usage()
        reserve = m.reserve(self.now, unseen)
        before = m.net(self.now, unseen)
        queue = []
        for request in requests:
            if not isinstance(request, dict):
                raise ValueError("invalid request")
            item = dict(request)
            group = item.pop("priority", "ordinary")
            if (group not in PRIORITY or set(item) != {"step", "cost", "seconds"} or
                    not _nat(item["step"]) or not item["step"] or
                    not _nat(item["seconds"]) or not item["seconds"] or
                    not _vector(item["cost"], len(m.limits), UNIT) or min(item["cost"]) <= 0):
                raise ValueError("invalid request")
            queue.append((PRIORITY[group], item))
        decisions = []
        # Stable order within each class. Do not spend a higher class's unmet need.
        stalled = None
        for rank, item in sorted(queue, key=lambda x: x[0]):
            if stalled is not None and rank > stalled:
                decision = {"status": "priority"}
            else:
                try:
                    decision = self._reserve(m, seats, **item)
                except Hold as exc:
                    decision = {"status": str(exc)}
                    if str(exc) not in ("done", "held"):
                        stalled = rank
            if preview:
                decision.pop("ticket", None)
            decisions.append(dict(step=item["step"], **decision))

        unseen, used, active = self._usage()
        spent = used.get(self.cycle, [0]*len(m.axes))
        net = m.usable(self.now, unseen)
        live = bool(self.window and self.now < self.window[0].end)
        return {"now": self.now, "status": "calculated", "cycle": self.cycle,
                "launch_authorized": False, "preview": preview, "limits": list(m.limits),
                "window_seconds": self.window[0].end - self.window[0].start if live else None,
                "reserve_before": list(reserve), "available_before": list(before),
                "spent_before": used_before.get(self.cycle, [0]*len(m.axes)),
                "seats_free_before": max(0, seats-active_before),
                "parallel_limit": sum(x["status"] == "fits" for x in decisions),
                "decisions": decisions, "checks": [self._check(m, seats, t) for t in check],
                "active": active, "seats_free": max(0, seats-active),
                "spent": spent, "available": list(net),
                "end": self.window[0].end if live else None,
                "carry": [w.carry for w in self.window],
                "budget": [w.budget for w in self.window] if live else [],
                "left": [min(net[i], max(0, w.budget - spent[i]))
                         for i, w in enumerate(self.window)] if live else None}


def calculate(*, tick, seats, events):
    """Replay the supplied facts from the beginning. Does not read or save state."""
    if not isinstance(events, list):
        raise ValueError("expected an event list")
    budget = _Budget(tick=tick, seats=seats)
    return [budget.signal(**event) for event in events]


def _missing_inputs(data):
    """Report only schema field names, never the caller's payload."""
    if not isinstance(data, dict) or set(data) - {"tick", "seats", "events"}:
        raise ValueError("invalid scenario")
    missing = {key for key in ("tick", "seats", "events") if data.get(key) is None}
    if missing:
        return sorted(missing)
    for event in data["events"]:
        if not isinstance(event, dict):
            raise ValueError("invalid event")
        if event.get("now") is None:
            missing.add("now")
        for group, fields in (("requests", ("step", "cost", "seconds")),
                              ("facts", ("step", "ticket", "state"))):
            for entry in event.get(group, ()):
                if not isinstance(entry, dict):
                    raise ValueError("invalid item")
                keys = fields
                if group == "facts" and entry.get("state") == "settled":
                    keys = (*keys, "actual", "finished")
                missing.update(group + "." + k for k in keys if entry.get(k) is None)
    return sorted(missing)


def main():
    import sys

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate key")
        return obj

    try:
        scenario = json.load(sys.stdin, object_pairs_hook=unique)
        missing = _missing_inputs(scenario)
        reports = [] if missing else calculate(**scenario)
        result = reports[-1] if reports else {
            "status": "missing", "unknown": missing or ["events"], "launch_authorized": False,
            "window_seconds": None, "parallel_limit": None, "budget": None, "left": None}
    except InconsistentExhaustion:
        print('{"status":"inconsistent-exhaustion","launch_authorized":false}', file=sys.stderr)
        return 2
    except (TypeError, ValueError, RecursionError):
        print('{"status":"invalid-scenario","launch_authorized":false}', file=sys.stderr)
        return 2
    print(json.dumps(result, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
