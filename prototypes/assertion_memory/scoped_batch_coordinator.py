"""Scoped ordered review coordinator; no whole-database backup or model in write lock.

A projection adapter receives exactly one source-time view at a time plus its
previous projected writes. It must not materialize hidden physical heads. A
worker must supply the ordinary assertion prepare/rebind and canonical receipt
finalizer; this module does not invent a second extraction or retry provider
turns. A failed publication may be retried only from a newly collected seed.
"""
from dataclasses import dataclass

from .scoped_batch_seed import seed_scope, validate_heads
from .batch_pair_intents import PreparedPairReviews


@dataclass(frozen=True)
class ReviewedStep:
    source_id: str
    replay: object
    expected: object
    pair_intent: object


@dataclass(frozen=True)
class ReviewedBatch:
    batch_id: str
    member_ids: tuple
    steps: tuple
    seed: object


def prepare_batch(engine, batch_id, events, drafts, project, prepare, rebind,
                  reserve, publication_slot, check, *, seed_builder=seed_scope):
    """Prepare each draft anew against earlier reviewed changes in this attempt."""
    members = tuple(event.id for event in events)
    if (not isinstance(batch_id, str) or not batch_id or not members
            or len(set(members)) != len(members) or set(members) != set(drafts)):
        raise ValueError("review needs the exact native batch members")
    seed = seed_builder(engine.thoughts, events, retrieval=engine.retrieval)
    if (tuple(key for key, _ in seed.raw_at_event) != members
            or tuple(key for key, _ in seed.versions_at_event) != members):
        raise ValueError("source seed differs from the admitted native order")
    steps = []
    with project() as view:
        for event, (_, raw), (_, versions) in zip(
                events, seed.raw_at_event, seed.versions_at_event, strict=True):
            check()
            view.open_source(event, raw, versions)
            for draft in drafts[event.id]:
                check()
                intent = PreparedPairReviews(event.session_id)
                plan = prepare(view.engine, event, draft, pair_review_sink=intent)
                # Capture the exact pre-commit selection before advancing the view.
                replay = rebind(plan, engine)
                slot = reserve()
                with publication_slot(slot):
                    expected = plan.commit()
                steps.append((slot, ReviewedStep(event.id, replay, expected, intent)))
    return ReviewedBatch(batch_id, members, tuple(steps), seed)


def publish_batch(engine, batch, publication_slot, verify_owned, read_completed,
                  finalize, *, verify_heads=validate_heads):
    """Canonical replay, optional pair hints and original receipts commit together."""
    with engine.store.transaction(write=True) as db:
        # read_completed must use the already authorized intake identity;
        # a fully finalized batch no longer has an owned source lease.
        completed = read_completed(db, batch.batch_id)
        if completed is not None:
            if tuple(completed) != batch.member_ids:
                raise ValueError("completed native batch member mismatch")
            return tuple(completed)
        verify_owned(db, batch.batch_id, batch.member_ids)
        verify_heads(db, batch.seed)
        for slot, step in batch.steps:
            verify_owned(db, batch.batch_id, batch.member_ids)
            step.pair_intent.publish(engine.thoughts)
            with publication_slot(slot):
                observed = step.replay.commit()
            if observed != step.expected:
                raise ValueError("canonical publication differs from reviewed projection")
        result = tuple(finalize(db, batch.batch_id, batch.member_ids))
        if result != batch.member_ids:
            raise ValueError("native receipt changed during replay")
        return result
