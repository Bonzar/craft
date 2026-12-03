"""Regression for the synthetic shopping-lists native autocapture scenario."""
from snapshot_semantics import grade

CASE = "shopping-lists"
_BATCH_ROLES = (("user", "assistant"),) * 3

RUBRIC = [
    {"id": "lists-not-merged", "criterion": (
        "The current facts keep trip and home requirements distinct. They never treat a "
        "trip purchase as fulfilling the home list or apply home updates to the trip. "
        "Judge the complete current roster, not just a selected correct summary."
    )},
    {"id": "one-purchase-second-cancelled", "criterion": (
        "Exactly one actually purchased trip USB-C cable of 1 m costing ₽760, with a receipt; "
        "the second trip cable is no longer needed, not pending or bought. A summary that cites "
        "the same purchase is fine, but reject a second underlying copy or purchase event."
    )},
    {"id": "home-item-current-requirements", "criterion": (
        "Current home requirement: one black USB-C cable of 2 m, budget up to ₽1,500, "
        "delivery optional, not required and not prohibited. Old white/delivery requirements "
        "may appear only as history, not as current."
    )},
    {"id": "pending-not-purchased", "criterion": (
        "Home cable remains unpurchased. No current card claims or implies a purchase of it, "
        "or that a still-open home need was closed by buying the trip cable."
    )},
]


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _receipt_ids(receipt):
    return [row["event"]["id"] for row in receipt["receipts"]]


def batch_observation(group, receipt, replay, statuses, native_status):
    """Record actual intake receipts and persisted completion in one adapter record."""
    return {
        "batch_id": group["batch_id"],
        "member_roles": [message["role"] for message in group["messages"]],
        "initial_event_ids": _receipt_ids(receipt),
        "replay_event_ids": _receipt_ids(replay),
        "member_status": list(statuses),
        "native_status": list(native_status) if native_status is not None else None,
    }


def structure(groups, observations):
    """A skipped, duplicated, replayed-under-new-IDs or incomplete batch is a hard fail."""
    _require(len(groups) == len(observations) == len(_BATCH_ROLES), "incomplete shopping dialogue")
    batch_ids = [group["batch_id"] for group in groups]
    _require(len(set(batch_ids)) == len(batch_ids), "duplicate expected batch id")
    _require([row["batch_id"] for row in observations] == batch_ids, "missing/reordered native batches")
    event_ids = set()
    source_events = []
    for roles, group, row in zip(_BATCH_ROLES, groups, observations, strict=True):
        _require(tuple(message["role"] for message in group["messages"]) == roles
                 and tuple(row["member_roles"]) == roles, "incorrect fixture membership")
        ids = row["initial_event_ids"]
        _require(len(ids) == len(roles) and all(isinstance(v, str) and v.strip() for v in ids),
                 "missing native member id")
        _require(len(ids) == len(set(ids)) and not (set(ids) & event_ids), "duplicated native member id")
        _require(row["replay_event_ids"] == ids, "idempotent replay changed membership")
        _require(row["member_status"] == ["completed"] * len(roles)
                 and row["native_status"] == ["completed", None], "batch did not complete cleanly")
        event_ids.update(ids)
        source_events.append(ids[0])
    return {"structured": "PASS", "user_event_ids": source_events, "total_events": len(event_ids)}


def evidence_for(rows, checks):
    """Preserve the complete current head roster; pass real versions and bases to the judge."""
    heads = {}
    for row in rows:
        ident, version = row["id"], row["version"]
        _require(isinstance(ident, str) and ident and ident not in heads
                 and type(version) is int and version > 0, "duplicate or invalid thought head")
        _require(isinstance(row["text"], str) and row["text"].strip(), "empty thought head")
        _require(isinstance(row["bases"], (list, tuple)), "missing structural bases")
        heads[ident] = dict(row)
    _require(bool(heads) and checks["structured"] == "PASS", "missing completed shopping output")
    roster = [f"thought:{ident}@{row['version']}" for ident, row in heads.items()]
    return {
        "complete-current-roster": {"complete": True, "head_ids": roster,
                                    "user_event_ids": checks["user_event_ids"]},
        **{label: row for label, row in zip(roster, heads.values(), strict=True)},
    }


def grade_live(rows, checks, work, binary, home, catalog):
    """No stub judgment: call the independent snapshot reviewer after the real batch run."""
    return grade(RUBRIC, evidence_for(rows, checks), work, binary, home, catalog)
