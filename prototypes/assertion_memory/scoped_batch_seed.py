"""Bounded source-time seed and physical guards for an ordered assertion planner.

This module does not activate a second Base or expose the fence records to models.
Use the ordinary ThoughtSelection eligibility and the exact dependency versions it
approved at each source cutoff. Call validate_heads inside the publisher's write
transaction before applying any planned change.
"""
from dataclasses import dataclass


class UnsafeProjection(ValueError):
    """A projection cannot represent the workload without weakening its fences."""


@dataclass(frozen=True)
class PhysicalHead:
    id: str
    version: int
    digest: str


@dataclass(frozen=True)
class ScopedSeed:
    # Source rows are split by cutoff; callers must never pass the union to a model.
    raw_at_event: tuple
    versions_at_event: tuple
    # Internal only. A head's version can be newer than all admitted versions.
    physical_heads: tuple


def _physical_head(db, identity):
    row = db.execute(
        "SELECT h.id,h.current_version,v.content_hash FROM memory_thoughts h "
        "JOIN memory_thought_versions v ON v.thought_id=h.id AND v.version=h.current_version "
        "WHERE h.id=?", (identity,),
    ).fetchone()
    if row is None or not isinstance(row[2], str) or not row[2]:
        raise UnsafeProjection("selected thought no longer has a direct physical head")
    return PhysicalHead(*row)


def validate_heads(db, seed):
    """Do not compare an admissible historical version to the current head."""
    for previous in seed.physical_heads:
        if _physical_head(db, previous.id) != previous:
            raise UnsafeProjection("canonical head changed before atomic publication")


def _raw_boundary(db, *, scope, session, cutoff, limit, byte_limit):
    where = (
        "FROM memory_raw_events e WHERE e.session_id=? AND e.scope=? AND e.recorded_at<=? "
        "AND EXISTS (SELECT 1 FROM memory_capture_jobs j WHERE j.event_id=e.id "
        "AND j.phase!='excluded') ORDER BY e.recorded_at,e.id LIMIT ?"
    )
    args = session, scope, cutoff, limit + 1
    sizes = db.execute(
        "SELECT length(CAST(e.prompt AS BLOB))+length(CAST(e.metadata AS BLOB)) " + where,
        args,
    ).fetchall()
    if len(sizes) > limit or sum(row[0] for row in sizes) > byte_limit:
        raise UnsafeProjection("raw source projection budget exhausted")
    return tuple(dict(row) for row in db.execute("SELECT e.* " + where, args))


def _closure(db, selection, raw_ids, *, limit, byte_limit):
    wanted, visited = [((row.id, row.version), row) for row in selection.list_thoughts()], {}
    size = 0
    while wanted:
        key, thought = wanted.pop()
        if key in visited:
            continue
        if len(visited) == limit:
            raise UnsafeProjection("thought projection version budget exhausted")
        # Check row size before reading the version, do not decode foreign rows.
        length = db.execute(
            "SELECT length(CAST(payload AS BLOB)) FROM memory_thought_versions "
            "WHERE thought_id=? AND version=?", key,
        ).fetchone()
        if length is None:
            raise UnsafeProjection("admitted dependency version missing")
        size += length[0]
        if size > byte_limit:
            raise UnsafeProjection("thought projection byte budget exhausted")
        if thought is None:
            thought = selection._node(key)
        if (thought is None or (thought.id, thought.version) != key
                or not selection._eligible(thought, db)):
            raise UnsafeProjection("dependency cannot be proven within source boundary")
        origin_id = thought.origin.get("event_id")
        if origin_id and origin_id not in raw_ids:
            raise UnsafeProjection("thought origin outside source boundary")
        for basis in thought.bases:
            if "event_id" in basis and basis["event_id"] not in raw_ids:
                raise UnsafeProjection("raw basis outside source boundary")
            if "thought_id" in basis:
                wanted.append(((basis["thought_id"], basis["version"]), None))
        visited[key] = thought
    return tuple(visited[key] for key in sorted(visited))


def seed_scope(canonical, events, *, retrieval=None, max_events=32, max_raw=1024,
               max_versions=4096, max_bytes=16_000_000, selection_factory=None,
               collect_slice=None):
    """Build ordered, separately scoped inputs without copying the canonical DB.

    Events must be the already leased source records in original native order.
    Refuse a mixed scope or a non-monotone recorded_at window instead of guessing.
    """
    if not all(type(value) is int and value > 0
               for value in (max_events, max_raw, max_versions, max_bytes)):
        raise ValueError("projection budgets must be positive")
    if not events or len(events) > max_events:
        raise UnsafeProjection("invalid native projection event count")
    from .storage import _timestamp
    if selection_factory is None:
        from .thought_selection import ThoughtSelection
        selection_factory = ThoughtSelection
    scope, session = events[0].scope, events[0].session_id
    if not scope or not session or any((row.scope, row.session_id) != (scope, session) for row in events):
        raise UnsafeProjection("mixed scope/session in native projection")
    cutoffs = [_timestamp(row.recorded_at) for row in events]
    if cutoffs != sorted(cutoffs) or len({row.id for row in events}) != len(events):
        raise UnsafeProjection("invalid native projection event order")
    raw, versions, heads = [], [], {}
    # Cutoffs often differ by only milliseconds, but retain the full ordinary
    # selection at each cutoff. Bound total stored material as well as each view.
    remaining = max_bytes
    with canonical.store.transaction() as db:
        for event, cutoff in zip(events, cutoffs, strict=True):
            view = _raw_boundary(db, scope=scope, session=session, cutoff=cutoff,
                                 limit=max_raw, byte_limit=remaining)
            raw_ids = {row["id"] for row in view}
            if event.id not in raw_ids:
                raise UnsafeProjection("leased event is not an admitted native source")
            if next(row["recorded_at"] for row in view if row["id"] == event.id) != cutoff:
                raise UnsafeProjection("leased source cutoff disagrees with persisted source")
            remaining -= sum(len(str(value).encode()) for row in view for value in row.values())
            if remaining < 0:
                raise UnsafeProjection("scoped projection byte budget exhausted")
            selection = selection_factory(canonical, scope=scope, recorded_as_of=cutoff,
                session_id=session, capture_bound=True, agent_bound=True, source_time=True,
                lexical_retrieval=retrieval, max_snapshot_versions=max_versions)
            if set(selection.capture_event_ids()) != raw_ids:
                raise UnsafeProjection("raw source cohort disagrees with ordinary admission")
            admitted = _closure(db, selection, raw_ids, limit=max_versions, byte_limit=remaining)
            for thought in admitted:
                physical = _physical_head(db, thought.id)
                prior = heads.setdefault(thought.id, physical)
                if prior != physical:
                    raise UnsafeProjection("physical guard changed during read snapshot")
                remaining -= db.execute("SELECT length(CAST(payload AS BLOB)) "
                    "FROM memory_thought_versions WHERE thought_id=? AND version=?",
                    (thought.id, thought.version)).fetchone()[0]
            raw.append((event.id, view))
            versions.append((event.id, admitted))
            if collect_slice is not None:
                collect_slice(db, event, selection, view, admitted)
    return ScopedSeed(tuple(raw), tuple(versions), tuple(heads[key] for key in sorted(heads)))
