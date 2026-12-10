"""Exact TEST-only host activation transaction. No systemd or credentials here.

All mutating steps require a caller-held exclusive local host lock. Host
methods are narrow capability calls, not shell commands. A post-marker entry
can only report committed state or restore the old generation.
"""
from dataclasses import dataclass, replace
from time import monotonic


class Guard(ValueError):
    pass


@dataclass(frozen=True)
class Witness:
    unit: str
    loaded: str
    running: str | None
    accepting: bool
    socket: str
    outside: str


@dataclass(frozen=True)
class Grant:
    old: str
    target: str
    socket: str
    outside: str
    deadline: float
    # Explicitly authorizes that the old gate can have active turns aborted.
    # An empty application queue is not equivalent to this approval.
    mode: str
    old_gate: str = ''
    target_gate: str = ''


@dataclass(frozen=True)
class Marker:
    old: str
    target: str
    socket: str
    outside: str
    phase: str
    mode: str
    old_gate: str = ''
    target_gate: str = ''


def need(predicate, message):
    if not predicate:
        raise Guard(message)


def same_boundary(w, m):
    need(w.socket == m.socket and w.outside == m.outside, "TEST socket or outside boundary changed")


def restore(host, m):
    need(m.phase in {"intent", "stopped", "installed", "restart_intent", "committed"}, "unknown durable phase")
    need(m.mode == "cold_bootstrap", "unknown durable activation authority")
    host.begin_recovery_budget()
    w = host.recovery_witness(m)
    same_boundary(w, m)
    need(w.unit in {m.old, m.target} and w.loaded in {m.old, m.target}
         and w.running in {None, m.old, m.target}, "TEST generation changed outside managed transaction")
    if m.phase == "committed":
        need((w.unit, w.loaded, w.running, w.accepting) == (m.target, m.target, m.target, True),
             "committed witness drifted; refuse to reapply")
        return "already_committed"
    if (w.unit,w.loaded,w.running,w.accepting) != (m.old,m.old,m.old,True):
        if w.running is not None or w.accepting:
            host.stop_test_socket_and_service()
        w = host.witness()
        same_boundary(w,m)
        need(w.running is None and not w.accepting, "TEST admission stop not proven")
        if w.unit != m.old:
            host.install_exact_unit(m.old)
        if host.witness().loaded != m.old:
            host.reload_exact_test_unit()
        host.start_existing_test_socket_and_service()
    host.require_read_only_health(m.old)
    w = host.witness()
    same_boundary(w,m)
    need((w.unit,w.loaded,w.running,w.accepting) == (m.old,m.old,m.old,True),
         "rollback readback failed")
    host.clear_durable_marker()
    return "rolled_back"


def activate(host, grant, *, clock=monotonic):
    with host.test_activation_lock():
        pending = host.read_durable_marker()
        if pending is not None:
            # Recovery deliberately needs neither a new grant nor new release
            # bytes; an old failed grant cannot start a second activation.
            return restore(host,pending)
        need(grant is not None and grant.mode == "cold_bootstrap",
             "explicit generation-bound rollout authority required")
        need(grant.old != grant.target and clock() < grant.deadline,
             "invalid or elapsed TEST rollout window")
        w = host.witness()
        same_boundary(w,grant)
        need((w.unit,w.loaded,w.running,w.accepting) == (grant.old,grant.old,grant.old,True),
             "old TEST generation is not exactly healthy")
        # Host must independently validate signed candidates and exact predecessor
        # before persisting rollback authority, not derive approval from witness.
        host.validate_activation_authority(grant)
        m=Marker(grant.old,grant.target,grant.socket,grant.outside,"intent",grant.mode,grant.old_gate,grant.target_gate)
        host.write_durable_marker(m)
        try:
            need(clock() < grant.deadline,"TEST window elapsed before admission stop")
            host.stop_test_socket_and_service()
            w=host.witness()
            same_boundary(w,m)
            need((w.unit,w.loaded,w.running,w.accepting)==(m.old,m.old,None,False),
                 "TEST admission stop not proven")
            host.write_durable_marker(replace(m,phase="stopped"))
            need(clock() < grant.deadline,"TEST window elapsed before unit swap")
            host.install_exact_unit(m.target)
            host.reload_exact_test_unit()
            w=host.witness()
            same_boundary(w,m)
            need((w.unit,w.loaded,w.running,w.accepting)==(m.target,m.target,None,False),
                 "candidate unit or admission gate drifted before restart")
            host.write_durable_marker(replace(m,phase="restart_intent"))
            need(clock() < grant.deadline,"TEST window elapsed before candidate start")
            host.start_existing_test_socket_and_service()
            host.require_read_only_health(m.target)
            need(clock() < grant.deadline,"TEST window elapsed before commit")
            w=host.witness()
            same_boundary(w,m)
            need((w.unit,w.loaded,w.running,w.accepting)==(m.target,m.target,m.target,True),
                 "candidate readback failed")
            host.write_durable_marker(replace(m,phase="committed"))
            return "committed"
        except Exception:
            # Recover ordinary errors immediately; crash/kill leaves old marker
            # for the next locked invocation. Never discard if rollback fails.
            if host.read_durable_marker() is not None:
                restore(host,host.read_durable_marker())
            raise
