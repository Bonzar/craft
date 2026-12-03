"""First SQLite slice materializer: admitted raw chronology and disclosed sidecars.

Call inside one canonical read transaction with ordinary ThoughtSelection at the
specific source cutoff. No full backup, external head payload, or proof for
another selection is exported. Loading a slice assumes a fresh projected store
with canonical schemas already initialized.
"""
from dataclasses import dataclass
import json

from .scoped_batch_seed import UnsafeProjection
from .thought_questions import applicable, proofs


@dataclass(frozen=True)
class Material:
    raws: tuple
    positions: tuple
    links: tuple
    question_proofs: tuple
    versions: tuple
    roots: tuple


_RAW = ("id","session_id","turn_id","prompt","actor","source","scope","recorded_at","metadata")


def snapshot_material(db, selection, raw, versions, *, max_rows=8192, max_bytes=16_000_000):
    if not all(type(value) is int and value > 0 for value in (max_rows,max_bytes)):
        raise ValueError("invalid projection budget")
    allowed = set(selection.capture_event_ids())
    if {row["id"] for row in raw} != allowed or len(raw) != len(allowed):
        raise UnsafeProjection("slice raw evidence differs from frozen admission")
    data = db.execute(
        "SELECT e.rowid,e.id,e.session_id,e.turn_id,e.prompt,e.actor,e.source,e.scope,"
        "e.recorded_at,e.metadata,p.position FROM memory_raw_events e LEFT JOIN "
        "memory_event_positions p ON p.event_id=e.id WHERE e.id IN "
        "(SELECT value FROM json_each(?)) ORDER BY e.rowid", (json.dumps(sorted(allowed)),)
    ).fetchall()
    if len(data) != len(allowed):
        raise UnsafeProjection("admitted raw continuity changed")
    raws, positions, links, kept_proofs = [], [], [], []
    remaining = max_bytes
    if len(versions) > max_rows:
        raise UnsafeProjection("projection version count exhausted")

    def add(target, row):
        nonlocal remaining
        remaining -= len(json.dumps(row, ensure_ascii=False).encode())
        if remaining < 0 or len(raws)+len(positions)+len(links)+len(kept_proofs)+len(versions) >= max_rows:
            raise UnsafeProjection("projection materialization budget exhausted")
        target.append(tuple(row))

    for row in data:
        add(raws, row[:-1])
        if row[-1] is not None:
            add(positions, (row[1], row[-1]))

    # Root approval was granted by ordinary source-time selection; closure
    # predecessors are included only as exact support, not link/proof endpoints.
    citations = {(v.id,v.version) for v in versions}
    roots = {(v.id,v.version) for v in selection.list_thoughts()}
    if len(citations) != len(versions) or not roots <= citations:
        raise UnsafeProjection("slice missing exact disclosed roots")
    for v in versions:
        from dataclasses import asdict
        # Include logical bytes, even if canonical storage compresses payloads.
        remaining -= len(json.dumps(asdict(v), ensure_ascii=False).encode())
        if remaining < 0:
            raise UnsafeProjection("projection thought byte budget exhausted")
    for wire in selection.links():
        source = wire["source_id"], wire["source_version"]
        target = wire["target_id"], wire["target_version"]
        if source not in roots or target not in roots:
            raise UnsafeProjection("link outside exact disclosed roots")
        add(links, (wire["id"], *source, *target, json.dumps(wire, ensure_ascii=False)))
    # Use frozen proof receipts, not arbitrary canonical SQL text; applicable
    # considers both initial and latest checked time just like ThoughtSelection.
    for key in sorted(roots):
        for row in selection._question_proofs.get(key, ()):
            accepted = [proof for proof in proofs(row) if applicable(proof,selection.context,first=True)
                        or applicable(proof,selection.context)]
            if accepted:
                # Keep no frontier belonging to an excluded proof.
                add(kept_proofs, (*key,row["question"],accepted[-1]["frontier"],
                                  json.dumps(accepted, ensure_ascii=False)))
    return Material(tuple(raws),tuple(positions),tuple(links),tuple(kept_proofs),tuple(versions),
                    tuple(sorted(roots)))


def install_versions(db, material, thoughts, physical_heads):
    """Build only exact admitted versions; never synthesize an opaque head.

    A projected writer backed by unmodified ThoughtStore cannot represent a
    live head hidden by source time. Refuse this slice rather than making a
    historical card writable. physical_heads stay out of the projected DB.
    """
    if not db.in_transaction:
        raise RuntimeError("materialization requires owned projected write transaction")
    roots = set(material.roots)
    known = {head.id: head.version for head in physical_heads}
    if any(known.get(identity) != version for identity,version in roots):
        raise UnsafeProjection("opaque head requires a canonical projection adapter")
    for version in material.versions:
        thoughts._insert(db, version, activate=(version.id,version.version) in roots)


def install_raw_and_sidecars(db, material):
    """Use only after admitted versions (including dependencies) are inserted.

    Fresh target slice required, never replace unrelated or projected writes.
    Caller owns the transaction and any normal capture-job phase recreation.
    """
    if not db.in_transaction:
        raise RuntimeError("materialization requires owned projected write transaction")
    db.executemany("INSERT INTO memory_raw_events(rowid,"+",".join(_RAW)+") VALUES (?,?,?,?,?,?,?,?,?,?)",
                   material.raws)
    db.executemany("INSERT INTO memory_event_positions(event_id,position) VALUES (?,?)",
                   material.positions)
    db.executemany("INSERT INTO memory_thought_links(id,source_id,source_version,target_id,"
                   "target_version,payload) VALUES (?,?,?,?,?,?)",material.links)
    db.executemany("INSERT INTO memory_thought_reuse_checks(thought_id,version,question,frontier,proofs)"
                   " VALUES (?,?,?,?,?)",material.question_proofs)
