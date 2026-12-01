"""Queue recalculation only for actual dependents of a changed thought."""
from types import SimpleNamespace

from .queue import CaptureQueue
from .thought_store import ThoughtConflict, ThoughtStore, _check_publication, same_meaning_version
from .thought_worker_queue import ThoughtWorkQueue


def enqueue_semantic_dependents(engine_or_store, previous, current, *, work_queue=None):
    """Enqueue semantically changed pinned bases, not graph neighbors.

    Uses the caller's transaction and processing cohort when provided. A
    repeated notification for the same version is coalesced by ThoughtWorkQueue.
    Returns the IDs for which queue state or cohort membership changed.
    """
    if previous is None or current is None:
        return ()
    if previous.id != current.id or previous.version > current.version:
        raise ValueError('dependency updates must advance the same thought')
    if previous.version == current.version or same_meaning_version(previous, current):
        return ()
    from .thought_answering import can_refresh

    if isinstance(engine_or_store, ThoughtStore):
        store = engine_or_store
        engine = SimpleNamespace(question_texts=store.questions)
    else:
        engine = engine_or_store
        store = engine.thoughts
        if not isinstance(store, ThoughtStore):
            raise TypeError('dependency updates require the canonical thought store')
    if work_queue is not None and work_queue.store is not store.store:
        raise ValueError('dependent queue must use the same database connection')

    with store.store.transaction(write=True) as db:
        _check_publication(db)
        if store.get(current.id) != current or store.get(previous.id, previous.version) != previous:
            raise ThoughtConflict('changed dependency no longer matches its published versions')

        cursor, changed, page_size = '', [], 100
        pins_changed = {(current.id,previous.version):True,(current.id,current.version):False}
        canonical_id = getattr(store,'resolve_alias',lambda identity: identity)
        while True:
            page = store.direct_dependents(current.id, limit=page_size, after_id=cursor)
            for dependent in page:
                if dependent.id == current.id or not can_refresh(engine, dependent):
                    continue
                for basis in dependent.bases:
                    if 'thought_id' not in basis or canonical_id(basis['thought_id'])!=current.id:
                        continue
                    pin = basis['thought_id'],basis['version']
                    if pin not in pins_changed:
                        pinned = store.get(*pin)
                        pins_changed[pin] = pinned is not None and (
                            pin[0]!=current.id or not same_meaning_version(pinned,current))
                    if not pins_changed[pin]:
                        continue
                    if work_queue is None:
                        work_queue = ThoughtWorkQueue(CaptureQueue(store.store))
                    if work_queue.enqueue_refresh(dependent, (current.id, current.version)):
                        changed.append(dependent.id)
                    break
            if len(page) < page_size:
                return tuple(changed)
            cursor = page[-1].id
