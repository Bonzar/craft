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



def circular_current_bases(store, target, bases):
    """Return exact offered current bases that would point back to the write target.

    A version DAG can still create a cycle when the next target head becomes
    current. Walk the current *meaning* projection, never changing provenance.
    Raw grounds, explicit historical input pins, and the target's prior-self
    lineage are not prospective current support edges.
    """
    if target is None:
        return frozenset()
    heads, versions = {}, {}

    def head(key):
        if key not in heads:
            heads[key] = store.get(key)
        return heads[key]

    def version(key, number):
        pin = key, number
        if pin not in versions:
            versions[pin] = store.get(key, number)
        return versions[pin]

    def reaches_target(start):
        pending, seen = [start], set()
        while pending:
            row = pending.pop()
            if row.id == target.id:
                return True
            marker = row.id, row.version
            if marker in seen:
                continue
            seen.add(marker)
            external = any('event_id' in b or b.get('thought_id') != row.id for b in row.bases)
            for basis in row.bases:
                key = basis.get('thought_id')
                if key is None:
                    continue
                number = basis['version']
                if key == row.id:
                    # Match current freshness: old self is attribution when
                    # the card has independent material of its own.
                    if not external and (old := version(key, number)) is not None:
                        pending.append(old)
                elif (current := head(key)) is not None and (
                        current.version == number or
                        same_meaning_version(version(key, number), current)):
                    pending.append(current)
        return False

    result = set()
    for basis in bases:
        key = basis.get('thought_id')
        if key in (None, target.id):
            continue
        number = basis.get('version')
        current = head(key)
        if current is None or current.version != number:
            # A source-time or explicitly selected historical revision
            # keeps its exact provenance; don't convert it to a live edge.
            continue
        if reaches_target(current):
            result.add((key, number))
    return frozenset(result)


def repair_circular_current_update(cycle, envelope, adapter, research, target, verified, *, question, assertion):
    """One sealed author repair, then ordinary independent review; fail closed."""
    from .frozen_source_envelope import FrozenObjection
    from .model import ModelError

    store = research.selection.thoughts
    draft, bases = verified[0]
    blocked = circular_current_bases(store, target, bases)
    if not blocked:
        return verified

    catalog = research.catalog()
    all_possible = circular_current_bases(store, target, catalog.bases)
    circular = blocked | all_possible
    forbidden = []
    for fragment in catalog.fragments:
        basis = catalog.bases[fragment.record_index]
        if (basis.get('thought_id'), basis.get('version')) in circular:
            forbidden.append(fragment.option)
    if not forbidden or not callable(getattr(cycle, 'repair', None)):
        raise ModelError('Current answer update needs independent, non-circular grounds')
    research.engine._emit('frozen_circular_current_ground_repair', option_count=len(forbidden))
    repaired = cycle.repair(envelope.digest, (FrozenObjection(
        0, forbidden[0], 'unsupported_claim',
        'The selected current support transitively already relies on this answer; it cannot support an update of itself. '
        'Do not cite circular options ' + ', '.join(map(str, forbidden))
        + '. Preserve independently supported claims and their raw or historical grounding; '
          'use only the sealed independent source fragments and make no unsupported claim.'),))
    if type(repaired) is not dict or set(repaired) != {0}:
        raise ModelError('Circular support repair must produce one grounded slot')
    reconsidered = adapter.review(cycle, envelope, catalog, repaired[0],
                                   question=None if assertion else question)
    if len(reconsidered) != 1:
        raise ModelError('Circular support repair must produce one reviewed answer')
    fixed, fixed_bases = reconsidered[0]
    if circular_current_bases(store, target, fixed_bases):
        raise ModelError('Circular support remains after frozen re-review')
    # A prior-self basis independently confirmed as the update target is
    # provenance, not evidence for the new meaning, and can be rebound below.
    # Do not silently remove independent raw or historical evidence options.
    required = [b for b in bases if 'event_id' in b or (
        b.get('thought_id') != target.id and (h := store.get(b['thought_id'])) is not None
        and h.version != b['version'])]
    if any(b not in fixed_bases for b in required):
        raise ModelError('Circular support repair discarded exact raw or historical evidence')
    if cycle.verify_target(envelope, question, {
        'id': target.id, 'version': target.version, 'question': target.question, 'text': target.text,
        **({'event_time': target.metadata['event_time']} if target.metadata.get('event_time') else {}),
    }, fixed, **({'assertion': True} if assertion else {})) != 'same':
        raise ModelError('Re-reviewed answer does not confirm the same update target')
    lineage = [b for b in bases if b.get('thought_id') == target.id and b.get('version') == target.version]
    fixed = dict(fixed, question=draft['question'])
    if assertion and draft.get('event_time') and not fixed.get('event_time'):
        fixed['event_time'] = draft['event_time']
    research.engine._emit('frozen_circular_current_ground_accepted', option_count=len(forbidden))
    return [(fixed, [*fixed_bases, *(b for b in lineage if b not in fixed_bases)])]
