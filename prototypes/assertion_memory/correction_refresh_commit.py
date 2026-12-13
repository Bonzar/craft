"""Internal opt-in SQLite transaction for one direct, checked correction refresh."""
from contextvars import ContextVar
import json

from .correction_refresh_evidence import catalog_reader
from .thought_corrections import RECHECKS
from .thought_store import ThoughtConflict

RECEIPTS='memory_owner_correction_refresh_receipts'

_ACTIVE = ContextVar('current_checked_owner_correction', default=None)


def pin_owner_correction(thoughts, db, basis):
    active=_ACTIVE.get()
    if active is None or active[0] is not thoughts or active[1] is not db:
        raise ValueError('Owner correction write requires the admitted checked refresh')
    _,_,cause,target=active
    _,card,version,revision,digest,lane,scope=cause
    expected=dict(thought_id=card,version=version,correction_revision=revision,digest=digest,lane=lane,scope=scope)
    if basis.get('owner_correction')!=expected or target.id==card:
        raise ThoughtConflict('Owner correction basis does not match the refresh cause')
    record,pin=catalog_reader(thoughts,db,lane=lane,scope=scope)(basis)
    if not isinstance(basis.get('meaning'),str) or basis['meaning']!=record['text']:
        raise ThoughtConflict('Selected owner correction text does not match its exact signed span')
    return dict(pin,meaning=record['text'])



def _key(cause):
    return json.dumps(cause,separators=(',',':'))


def completed_direct_refresh(thoughts, db, cause, target_id):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",(RECEIPTS,)).fetchone():
        return None
    row=db.execute(f'SELECT dependent_version FROM {RECEIPTS} WHERE cause=? AND dependent_id=?',
                   (_key(cause),target_id)).fetchone()
    if row is None:
        return None
    current=thoughts.get(target_id)
    if current is None or current.version!=row[0]:
        raise ThoughtConflict('Owner correction replay no longer names the current dependent')
    return current


def persist_checked_direct_refresh(engine, target, cause, draft, checked_bases, *, question, guard):
    """Called only with the checked output of the existing verifier.

    `guard` is the existing work-claim lease check. No caller is wired by default.
    """
    from .thought_publication import publish
    from .thought_engine_contract import PROTOCOL
    from .correction_entitlement import source_card_scope

    kind,card,version,revision,digest,lane,scope=cause
    if (kind!='owner_correction_text_v1' or target.origin.get('kind')!='inference'
            or target.metadata.get('protocol')!=PROTOCOL or target.metadata.get('verification')!='accepted'
            or target.question!=question or draft.get('question')!=question
            or sum('owner_correction' in b for b in checked_bases)!=1
            or not callable(guard)):
        raise ThoughtConflict('Not a checked direct owner correction refresh')
    thoughts=engine.thoughts
    with engine.store.transaction(write=True) as db:
        guard(db)
        replay=completed_direct_refresh(thoughts,db,cause,target.id)
        if replay is not None:
            # The worker must not republish or fabricate a newer receipt.
            if replay.text!=draft.get('text') or replay.bases!=checked_bases:
                raise ThoughtConflict('Owner correction replay changed checked material')
            for basis in replay.bases:
                if 'owner_correction' in basis:
                    catalog_reader(thoughts,db,lane=lane,scope=scope)(basis)
            return replay
        if thoughts.get(target.id)!=target or source_card_scope(
                thoughts,db,thought_id=card,expected_version=version)!=scope:
            raise ThoughtConflict('Correction target changed')
        independent=independent_material(engine,db,target,cause)
        require_preserved_bases(independent,checked_bases)
        if db.execute(f'SELECT 1 FROM {RECHECKS} WHERE thought_id=? AND thought_version=? '
                      'AND correction_revision=? AND dependent_id=?',(card,version,revision,target.id)).fetchone() is None:
            raise ThoughtConflict('Owner correction recheck is no longer pending')
        token=_ACTIVE.set((thoughts,db,cause,target))
        try:
            result=publish(engine,[(draft,checked_bases)],origin=target.origin,target=target,rebuild=False)[0]
            if result.id!=target.id or result.version!=target.version+1 or result.metadata.get('verification')!='accepted':
                raise ThoughtConflict('Checked correction did not publish the exact dependent')
            from .thought_query import _Frame, _frontier, _load
            frame=_Frame(question)
            _load(engine,frame)
            thoughts.save_question_check(result,question,_frontier(engine,frame,result))
            db.execute(f'CREATE TABLE IF NOT EXISTS {RECEIPTS} (cause TEXT NOT NULL,'
                       'dependent_id TEXT NOT NULL,dependent_version INTEGER NOT NULL,'
                       'PRIMARY KEY(cause,dependent_id),FOREIGN KEY(dependent_id,dependent_version) '
                       'REFERENCES memory_thought_versions(thought_id,version))')
            db.execute(f'INSERT INTO {RECEIPTS} VALUES (?,?,?)',(_key(cause),result.id,result.version))
            if db.execute(f'DELETE FROM {RECHECKS} WHERE thought_id=? AND thought_version=? '
                          'AND correction_revision=? AND dependent_id=?',(card,version,revision,target.id)).rowcount!=1:
                raise ThoughtConflict('Correction ACK lost its exact cause')
            # Older rows for the same dependency are superseded only by this
            # exact checked write; they were never individually accepted.
            db.execute(f'DELETE FROM {RECHECKS} WHERE thought_id=? AND thought_version=? '
                       'AND correction_revision<? AND dependent_id=?',(card,version,revision,target.id))
            guard(db)
            return result
        finally:
            _ACTIVE.reset(token)


def _correction_anchor(basis,card,version):
    addr=basis.get('owner_correction',basis)
    return (addr.get('thought_id'),addr.get('version'))==(card,version)


def independent_material(engine,db,target,cause):
    """Preserve other exact same-scope raw/source support in a mixed answer."""
    from dataclasses import asdict
    from .correction_entitlement import source_card_scope
    from .queue import _event
    from .thought_store import _span
    _,card,version,_,_,lane,scope=cause
    if (target.metadata.get('selection_context') is not None or len(target.bases)>16
            or sum(_correction_anchor(b,card,version) for b in target.bases)!=1):
        raise ThoughtConflict('Unsupported owner correction refresh topology')
    result=[]
    for basis in target.bases:
        if _correction_anchor(basis,card,version):
            continue
        if 'event_id' in basis:
            row=db.execute('SELECT * FROM memory_raw_events WHERE id=?',(basis['event_id'],)).fetchone()
            if row is None or row['scope']!=scope or not engine._raw_allowed(asdict(_event(row))):
                raise ThoughtConflict('Independent raw basis left the admitted scope')
            record={'role':'material','verification':'original_source',
                    'text':_span(row['prompt'],basis.get('span'))}
        elif 'thought_id' in basis:
            if source_card_scope(engine.thoughts,db,thought_id=basis['thought_id'],
                                 expected_version=basis['version'])!=scope:
                raise ThoughtConflict('Independent source thought left the admitted scope')
            old=engine.thoughts.get(basis['thought_id'],basis['version'])
            if old is None or not engine._fresh(old):
                raise ThoughtConflict('Independent source thought needs its own fresh check')
            record=dict(engine._content(old),role='material',
                        text=_span(old.text,basis.get('span')))
        else:
            raise ThoughtConflict('Another owner correction requires its own admitted check')
        checked=engine.thoughts._pin_basis(db,basis)
        result.append((record,checked))
    return result


def require_preserved_bases(independent, checked):
    native=[b for b in checked if 'owner_correction' not in b]
    def contains(old,new):
        if any(old.get(k)!=new.get(k) for k in ('event_id','thought_id','version')):
            return False
        span=old.get('span')
        selected=new.get('span')
        return span is None or selected is not None and span['start']<=selected['start']<selected['end']<=span['end']
    if (any(not any(contains(old,new) for new in native) for _,old in independent)
            or any(not any(contains(old,new) for _,old in independent) for new in native)):
        raise ThoughtConflict('Reviewed correction did not preserve each independent basis')


def stage_supported_owner_correction(thoughts, db, card, version, revision, *, entitlement, dependent_id=None, queue_selector=None):
    """Bridge at most 32 exact direct correction causes; busy work is never overwritten."""
    from datetime import datetime,timezone
    from .correction_refresh_evidence import current_text_correction_cause
    from .correction_entitlement import source_card_provenance
    from .thought_worker_queue import ThoughtWorkQueue
    from .thought_processing_selection import maintenance_predicate
    from .thought_engine_contract import PROTOCOL
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='memory_thought_work'").fetchone():
        return False
    where='' if dependent_id is None else ' AND dependent_id=?'
    args=(card,version,revision) if dependent_id is None else (card,version,revision,dependent_id)
    entries=db.execute(f'SELECT dependent_id FROM {RECHECKS} WHERE thought_id=? AND thought_version=? '
                       'AND correction_revision=?'+where+' ORDER BY dependent_id LIMIT 33',args).fetchall()
    if not entries or len(entries)>32:
        return False
    try:
        provenance=source_card_provenance(db,thought_id=card,expected_version=version)
        if (provenance.scope!=entitlement.canonical_scope or len(provenance.sessions)!=1
                or len(provenance.session_bases)!=1):
            return False
        session=next(iter(provenance.sessions))
        cause=current_text_correction_cause(thoughts,db,card,version,lane=entitlement.lane,
                                            scope=entitlement.canonical_scope)
    except (ValueError,ThoughtConflict):
        return False
    if cause[3]!=revision:
        return False
    now=datetime.now(timezone.utc).isoformat(timespec='microseconds')
    staged=False
    for entry in entries:
        target=thoughts.get(entry[0])
        if (target is None or target.origin.get('kind')!='inference' or not target.question
                or target.metadata.get('selection_context') is not None or len(target.bases)>16
                or target.metadata.get('protocol')!=PROTOCOL or target.metadata.get('verification')!='accepted'
                or sum(_correction_anchor(b,card,version) for b in target.bases)!=1
                or db.execute("SELECT 1 FROM memory_thought_work WHERE thought_id=? AND status IN ('pending','running')",
                              (target.id,)).fetchone()):
            continue
        # Use the exact stock maintenance selector on the staged cause. A
        # signed correction grants no admission to a fresh/capture queue.
        db.execute('SAVEPOINT owner_correction_admission')
        try:
            inserted=ThoughtWorkQueue.request_in_transaction(db,target,'refresh',cause,now=now,sessions=(session,))
            predicate,params=maintenance_predicate(db,queue_selector,'w')
            admitted=db.execute('SELECT 1 FROM memory_thought_work w WHERE w.thought_id=? AND '+predicate,
                                (target.id,*params)).fetchone() is not None
            if not admitted:
                db.execute('ROLLBACK TO owner_correction_admission')
            staged=(inserted and admitted) or staged
        except BaseException:
            db.execute('ROLLBACK TO owner_correction_admission')
            raise
        finally:
            db.execute('RELEASE owner_correction_admission')
    return staged


def restage_correction_for_idle_head(thoughts,db,dependent_id,*,entitlement,queue_selector=None):
    """Bounded retry at the existing work terminal boundary; no separate worker/poll loop."""
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name=?",(RECHECKS,)).fetchone():
        return False
    entries=db.execute(f'SELECT thought_id,thought_version,max(correction_revision) FROM {RECHECKS} '
        'WHERE dependent_id=? GROUP BY thought_id,thought_version ORDER BY thought_id LIMIT 2',(dependent_id,)).fetchall()
    if len(entries)!=1:
        return False
    card,version,revision=entries[0]
    return stage_supported_owner_correction(thoughts,db,card,version,revision,
                                             entitlement=entitlement,dependent_id=dependent_id,queue_selector=queue_selector)
