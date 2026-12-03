"""Opt-in bridge into ordinary native batch publication; no second writer."""
from copy import copy
from dataclasses import dataclass, replace

from .atomic_batch_reservations import Reservation, publication_slot
from .scoped_batch_coordinator import prepare_batch
from .scoped_batch_seed import validate_heads, UnsafeProjection


def _for_publication(plan, live_engine):
    research = copy(plan.research)
    selection = copy(research.selection)
    for name in ("_selected", "_observed_heads", "_nodes"):
        setattr(selection, name, getattr(selection, name).copy())
    selection.thoughts, selection.store = live_engine.thoughts, live_engine.store
    selected_engine = copy(research.engine)
    selected_engine.thoughts, selected_engine.store = selection, live_engine.store
    research.selection, research.engine = selection, selected_engine
    return replace(plan, research=research)


@dataclass
class _WorkerReplay:
    worker: object
    slot: object
    step: object
    completed: bool = False

    def commit(self):
        # Called from ThoughtWorker._process_source_claim under the ordinary
        # claim's publication_guard. Never call the model from this method.
        if self.completed:
            raise UnsafeProjection("reviewed source step cannot be replayed twice")
        self.step.pair_intent.publish(self.worker.engine.thoughts)
        with publication_slot(self.slot):
            observed = self.step.replay.commit()
        if observed != self.step.expected:
            raise UnsafeProjection("worker publication differs from reviewed projection")
        self.completed = True
        return observed


def prepare_worker_window(worker, events, admitted, bound, check):
    """Prepare after the one complete native extraction, before writer lock."""
    from .capture_question_research import prepare_assertion
    from .diagnostic_privacy import diagnostic_scope
    from .thought_processing_selection import canonical_session_id, processing_cohort

    ids = tuple(e.id for e in events)
    entries = {event.id: [] for event in admitted}
    if not admitted:
        return ids, None, entries
    project = getattr(worker, "scoped_projection_factory", None)
    seed_builder = getattr(worker, "scoped_seed_builder", None)
    if not callable(project) or not callable(seed_builder):
        raise UnsafeProjection("scoped projection+seed factory must be configured together")

    def prepare(engine, event, draft, *, pair_review_sink):
        with processing_cohort((canonical_session_id(event),)), diagnostic_scope():
            return prepare_assertion(engine, event, draft, lambda: worker.capture_cycle(event.id),
                context_limit=worker.context_limit, pair_review_sink=pair_review_sink)

    batch = prepare_batch(worker.engine, worker.capture_batch_id, admitted, bound,
        project, prepare, _for_publication, Reservation.new, publication_slot, check,
        seed_builder=seed_builder)
    for slot, step in batch.steps:
        entries[step.source_id].append(_WorkerReplay(worker, slot, step))
    return ids, batch.seed, entries


def guard_worker_window(worker, db, claims, window):
    """Fence the original native ID/ordinal ordering and the scoped snapshot."""
    ids, seed, _ = window
    if tuple(claim.job.event_id for claim in claims) != ids:
        raise UnsafeProjection("live claims changed since native batch review")
    batch_id = worker.capture_batch_id
    row = db.execute("SELECT state FROM memory_capture_batches WHERE batch_id=?",(batch_id,)).fetchone()
    if row is None or row[0] != "dispatching":
        raise UnsafeProjection("native dispatch fence is not owned")
    members = db.execute("SELECT event_id FROM memory_capture_batch_members "
                         "WHERE batch_id=? ORDER BY ordinal",(batch_id,)).fetchall()
    if tuple(row[0] for row in members) != ids:
        raise UnsafeProjection("native batch membership changed since review")
    for claim in claims:
        worker.queue._assert_owned(db, claim)
    if seed is not None:
        validate_heads(db, seed)


def finalize_worker_window(worker, db, window):
    """Set the parent completion receipt alongside its source member receipts."""
    ids, _, plans = window
    if any(not plan.completed for steps in plans.values() for plan in steps):
        raise UnsafeProjection("ordinary source worker did not consume every reviewed step")
    if any(worker.queue.get(event_id).status != "completed" for event_id in ids):
        raise UnsafeProjection("native batch has an unfinished member")
    changed = db.execute("UPDATE memory_capture_batches SET state='completed',error_code=NULL "
                         "WHERE batch_id=? AND state='dispatching'",
                         (worker.capture_batch_id,)).rowcount
    if changed != 1:
        raise UnsafeProjection("native batch receipt lost its owned dispatch fence")
