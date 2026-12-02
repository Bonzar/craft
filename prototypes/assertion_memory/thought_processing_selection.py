"""Processing permission and causal cohorts, separate from readable knowledge."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import re
from .processing_control import paused as processing_paused
from .session_api import _SOURCE_SESSION

FRESH_MAC_ONLY = object()
OWNER_POLICY = object()

_COHORT=ContextVar('thought_processing_cohort',default=None)


def normalize_session_ids(values):
    if values is None or values is FRESH_MAC_ONLY or values is OWNER_POLICY:return values
    if not isinstance(values,(tuple,list)) or any(not isinstance(value,str) or not value.strip() for value in values):
        raise ValueError('processing_session_ids must be null or nonempty session ID strings')
    return tuple(dict.fromkeys(values))


@contextmanager
def processing_cohort(session_ids):
    token=_COHORT.set(normalize_session_ids(session_ids))
    try:yield
    finally:_COHORT.reset(token)


def current_cohort():
    return _COHORT.get()


def canonical_session_id(raw):
    metadata=raw.metadata if hasattr(raw,'metadata') else raw.get('metadata',{})
    if isinstance(metadata,str):metadata=json.loads(metadata)
    native=metadata.get('native_session_id')
    return native if isinstance(native,str) and native.strip() else raw.session_id if hasattr(raw,'session_id') else raw['session_id']


def _alias(value):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',value):raise ValueError('SQL alias must be an identifier')
    return value


def _exists(db,table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() is not None


def source_predicate(session_ids,alias='e',*,db=None):
    ids=normalize_session_ids(session_ids)
    if ids is None or ids is OWNER_POLICY:return '1',[]
    if not ids:return '0',[]
    if ids is FRESH_MAC_ONLY:
        if db is None:
            raise ValueError('Fresh-only selection requires the lane database')
        if not _exists(db,'memory_fresh_mac_events'):
            return '0',[]
        from .queue_session_control import read
        from .queue_processing_policy import has_saved
        from .processing_control import INITIAL
        selected,revision=read(db)
        fresh=_alias(alias)+'.id IN (SELECT event_id FROM memory_fresh_mac_events)'
        if revision==INITIAL or has_saved(db):
            return fresh,[]
        explicit,args=source_predicate(selected,alias)
        return f'({fresh}) AND ({explicit})',args
    source=_SOURCE_SESSION.replace('e.',_alias(alias)+'.')
    return source+' IN (SELECT value FROM json_each(?))',[json.dumps(ids)]


def source_claim_predicate(db, session_ids, event_alias='e', job_alias='j'):
    from .queue_processing_policy import source_predicate as policy_scope
    source,args=source_predicate(session_ids,event_alias,db=db)
    policy,policy_args=policy_scope(db,event_alias=_alias(event_alias),job_alias=_alias(job_alias))
    return f'({source}) AND ({policy})',[*args,*policy_args]


def maintenance_predicate(db,session_ids,alias='w'):
    ids=normalize_session_ids(session_ids)
    from .queue_processing_policy import explicit, maintenance_predicate as owner_scope
    policy=explicit(db)
    if ids is OWNER_POLICY or (ids is None or ids is FRESH_MAC_ONLY) and policy is not None:
        return (owner_scope(db,policy,alias=_alias(alias),admitted_only=ids is FRESH_MAC_ONLY)
                if policy is not None else ('0',[]))
    if ids is None:return '1',[]
    if not ids or not _exists(db,'memory_thought_cause_sessions'):return '0',[]
    alias=_alias(alias)
    # Existing maintenance coalesces causes and a caller can report a query-session
    # claim. Do not schedule that broader queue from merely trusted raw delivery.
    if ids is FRESH_MAC_ONLY:return '0',[]
    legacy=('EXISTS(SELECT 1 FROM memory_thought_work_causes pc JOIN memory_thought_cause_sessions ps '
        'ON ps.thought_id=pc.thought_id AND ps.cause=pc.cause WHERE pc.thought_id='+alias+'.thought_id '
        'AND pc.generation>'+alias+'.completed_generation AND ps.session_id IN (SELECT value FROM json_each(?)))')
    if policy is None:
        return legacy,[json.dumps(ids)]
    scope,args=owner_scope(db,policy,alias=alias)
    return f'({legacy}) AND ({scope})',[json.dumps(ids),*args]


def pending_cohort(db,task,allowed):
    if not _exists(db,'memory_thought_cause_sessions'):return None
    ids=normalize_session_ids(allowed)
    if ids is FRESH_MAC_ONLY:
        from .queue_processing_policy import explicit
        if explicit(db) is None:return ()
        ids=None
    if ids is OWNER_POLICY:ids=None
    clause=' AND ps.session_id IN (SELECT value FROM json_each(?))' if ids is not None else ''
    args=[task['thought_id'],task['completed_generation'],task['generation']]
    if ids is not None:args.append(json.dumps(ids))
    rows=db.execute('SELECT DISTINCT ps.session_id FROM memory_thought_work_causes pc '
        'JOIN memory_thought_cause_sessions ps ON ps.thought_id=pc.thought_id AND ps.cause=pc.cause '
        'WHERE pc.thought_id=? AND pc.generation>? AND pc.generation<=?'+clause+' ORDER BY ps.session_id',args)
    values=tuple(row[0] for row in rows)
    return values if values else None


def processing_deadline(db,session_ids,*,now,with_model=True,lane='all',include_batches=False,include_pairs=False):
    """Read-only scheduler probe; never build engines, migrate schema, or load bodies."""
    if lane not in ('all','source','maintenance'):raise ValueError('unknown processing lane')
    ids=normalize_session_ids(session_ids)
    if not with_model or processing_paused(db):return None
    if include_batches and lane!='maintenance':
        from .capture_batch import needs_wake
        if needs_wake(db):return now
    if ids==():return None
    if ids is FRESH_MAC_ONLY:
        from .fresh_processing import ensure_selector
        if not ensure_selector(db):
            # An authenticated batch stream may have admitted maintenance, even before any legacy raw admission.
            if lane=='source':return None
            lane='maintenance'
    deadlines=[]
    if lane!='maintenance' and _exists(db,'memory_raw_events') and _exists(db,'memory_capture_jobs'):
        where,args=source_claim_predicate(db,ids)
        deadlines.append(db.execute("SELECT min(CASE j.status WHEN 'running' THEN j.lease_until WHEN 'waiting_model' THEN ? ELSE j.available_at END) "
            'FROM memory_capture_jobs j JOIN memory_raw_events e ON e.id=j.event_id '
            "WHERE j.status IN ('pending','running','waiting_model') "
            "AND json_extract(e.metadata,'$.capture_batch_id') IS NULL AND "+where,[now,*args]).fetchone()[0])
    if lane!='source' and _exists(db,'memory_thought_work'):
        where,args=maintenance_predicate(db,ids)
        deadlines.append(db.execute("SELECT min(CASE w.status WHEN 'running' THEN w.lease_until ELSE w.available_at END) "
            "FROM memory_thought_work w WHERE w.status IN ('pending','running') AND "+where,args).fetchone()[0])
    if include_pairs and lane!='source':
        from .processing_duplicates import pair_deadline
        deadlines.append(pair_deadline(db,ids))
    return min(value for value in deadlines if value is not None) if any(value is not None for value in deadlines) else None



def pending_sources(queue, session_id, event_ids, *, capture_batch_id=None):
    from .thought_source_policy import event_eligibility
    events = []
    now = queue._time()
    for event_id in event_ids:
        event = queue.get_event(event_id)
        job = queue.get(event_id)
        if event is None or canonical_session_id(event) != session_id or (capture_batch_id is None and not event_eligibility(event)['allowed']):
            raise ValueError(f'source event is outside the admitted session: {event_id}')
        if event.metadata.get('capture_batch_id') != capture_batch_id:
            raise ValueError('source event belongs to a different capture dispatch mode')
        if (job is None or job.event_id != event_id or job.phase != 'extract'
                or job.extracted_ids or not _is_ready(queue, job, now)):
            raise ValueError(f'source event is not ready for initial generation: {event_id}')
        events.append(event)
    if capture_batch_id is not None:
        return events  # exact producer order, not adjacent clocks
    return sorted(events, key=lambda event: (
        event.metadata.get('source_message_at') or event.recorded_at, event.id))


def _is_ready(queue, job, now):
    return (job.status == 'waiting_model'
            or (job.status == 'pending' and job.available_at <= now)
            or (job.status == 'running' and job.attempts < queue._max_attempts
                and queue._has_expired_claim(job.id, now)))
