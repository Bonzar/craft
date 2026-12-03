"""Atomic generic raw batch intake. Members remain individual source events."""
import hashlib
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar

from . import capture_batch_attempt as audit

BATCH_ID = re.compile(r'[0-9a-f]{64}')
MAX_MEMBERS = 128
MAX_RAW_CHARACTERS = 256000
OPTIONAL = frozenset(('position','scope','source_message_at','source_message_clock_basis','timezone','artifact_ids'))
REQUIRED = frozenset(('session_id','message_id','actor_id','role','text','source','delivery'))
_API_AUTHORIZED = ContextVar('capture_batch_api_authorized', default=False)
_ATOMIC_MEMBER_PUBLICATION = ContextVar('capture_batch_member_publication', default=False)
_WRITE_CONFLICT_CODE = 'atomic_rollback_write_version_conflict'


class _LocalAtomicWriteConflict(RuntimeError):
    """Only the outer atomic publication may allow replay of this local failure."""


@contextmanager
def atomic_member_publication():
    token = _ATOMIC_MEMBER_PUBLICATION.set(True)
    try:
        yield
    finally:
        _ATOMIC_MEMBER_PUBLICATION.reset(token)


def local_atomic_write_conflict(error):
    if _ATOMIC_MEMBER_PUBLICATION.get():
        audit.note_save_fault(error)
        from .thought_store import ThoughtVersionConflict
        if isinstance(error, ThoughtVersionConflict):
            # Use a fixed reason, never the source contents or the original
            # exception (restricted conversations use this path too).
            raise _LocalAtomicWriteConflict(_WRITE_CONFLICT_CODE) from None



@contextmanager
def authorized_machine_batch():
    """The authenticated, lane-scoped API grants batch intake, not device identity."""
    token = _API_AUTHORIZED.set(True)
    try:
        yield
    finally:
        _API_AUTHORIZED.reset(token)


def digest(document):
    return hashlib.sha256(json.dumps(document,sort_keys=True,separators=(',',':'),
                               ensure_ascii=True,allow_nan=False).encode('ascii')).hexdigest()


def schema(db):
    db.execute('CREATE TABLE IF NOT EXISTS memory_capture_batches ('
               'batch_id TEXT PRIMARY KEY, stream_id TEXT NOT NULL, session_id TEXT NOT NULL, '
               'member_digest TEXT NOT NULL, request_digest TEXT NOT NULL, '
               'state TEXT NOT NULL, error_code TEXT)')
    db.execute('CREATE INDEX IF NOT EXISTS memory_capture_batch_state ON memory_capture_batches(state)')
    db.execute('CREATE TABLE IF NOT EXISTS memory_capture_batch_members ('
               'batch_id TEXT NOT NULL REFERENCES memory_capture_batches(batch_id) ON DELETE CASCADE, '
               'ordinal INTEGER NOT NULL, event_id TEXT UNIQUE NOT NULL '
               'REFERENCES memory_raw_events(id) ON DELETE CASCADE, PRIMARY KEY(batch_id,ordinal))')
    db.execute("CREATE TRIGGER IF NOT EXISTS memory_capture_batch_no_partial_delete "
               "BEFORE DELETE ON memory_raw_events WHEN EXISTS (SELECT 1 "
               "FROM memory_capture_batch_members m JOIN memory_capture_batches b "
               "ON b.batch_id=m.batch_id WHERE m.event_id=OLD.id AND b.state IN ('pending','dispatching')) "
               "BEGIN SELECT RAISE(ABORT,'active raw batch must be cancelled atomically'); END")


def batch_table_exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_capture_batches'").fetchone() is not None


def active_member(db,event_id):
    return (batch_table_exists(db) and db.execute(
        "SELECT 1 FROM memory_capture_batch_members m JOIN memory_capture_batches b "
        "ON b.batch_id=m.batch_id WHERE m.event_id=? AND b.state IN ('pending','dispatching')",
        (event_id,)).fetchone() is not None)


def capture(service, batch_id, messages):
    """Authorize once; commit the exact envelope and individual source receipts once."""
    if not _API_AUTHORIZED.get():
        raise ValueError('raw batches require the authenticated machine API')
    from .thought_service import ThoughtService
    if not isinstance(service,ThoughtService):
        raise ValueError('raw batches require the canonical thought runtime')
    if not isinstance(batch_id,str) or not BATCH_ID.fullmatch(batch_id):
        raise ValueError('invalid stable batch identity')
    if type(messages) is not list or not 1<=len(messages)<=MAX_MEMBERS:
        raise ValueError('unsupported batch member count')
    for row in messages:
        if (type(row) is not dict or not REQUIRED <= row.keys() <= REQUIRED|OPTIONAL
                or any(not isinstance(row[k],str) or not row[k].strip() for k in REQUIRED-{'delivery'})
                or type(row['delivery']) is not dict or set(row['delivery'])!={'stream_id','epoch','seq'}):
            raise ValueError('invalid batch member')
    if sum(len(row['text']) for row in messages)>MAX_RAW_CHARACTERS:
        raise ValueError('batch content exceeds the cumulative character limit')
    first=messages[0]
    session=first['session_id']
    scope=first.get('scope','default')
    stream,epoch,seq=(first['delivery'][k] for k in ('stream_id','epoch','seq'))
    members=[row['message_id'] for row in messages]
    if (type(seq) is not int or seq<1 or len(set(members))!=len(members)
            or any(row['session_id']!=session or row.get('scope','default')!=scope or row['delivery']!={'stream_id':stream,'epoch':epoch,'seq':seq+i}
                   for i,row in enumerate(messages))):
        raise ValueError('batch requires one scope and stream, distinct messages and consecutive ordered delivery')
    # An ownership-validated epoch may rotate without changing the same envelope.
    member_digest=digest(members)
    request_digest=digest([row | {'delivery':{k:v for k,v in row['delivery'].items() if k!='epoch'}} for row in messages])
    with service.store.transaction(write=True) as db:
        schema(db)
        from .ingest_streams import _owned, schema as stream_schema
        stream_schema(db)
        if _owned(db,stream,epoch)['session_id'] != session:
            raise ValueError('batch does not belong to the registered session')
        prior=db.execute('SELECT stream_id,session_id,member_digest,request_digest FROM memory_capture_batches WHERE batch_id=?',
                         (batch_id,)).fetchone()
        identity=(stream,session,member_digest,request_digest)
        if prior is not None and tuple(prior)!=identity:
            raise ValueError('batch identity is immutable')
        if prior is not None:
            held=db.execute('SELECT count(*) FROM memory_capture_batch_members WHERE batch_id=?',
                            (batch_id,)).fetchone()[0]
            if held!=len(members):
                raise ValueError('cannot replay a batch after a member was removed')
        if prior is None:
            placeholders=','.join('?' for _ in members)
            if db.execute('SELECT 1 FROM memory_message_receipts WHERE session_id=? AND message_id IN ('+placeholders+') LIMIT 1',
                          (session,*members)).fetchone():
                raise ValueError('cannot rebundle older individually captured messages')
            db.execute("INSERT INTO memory_capture_batches VALUES(?,?,?,?,?,'pending',NULL)",(batch_id,*identity))
        receipts=[]
        for i,row in enumerate(messages):
            result=service.capture_message(**(row|{'position':row.get('position')}),_capture_batch_id=batch_id)
            event=result['event']['id']
            if prior is None:
                db.execute('INSERT INTO memory_capture_batch_members VALUES(?,?,?)',(batch_id,i,event))
            elif db.execute('SELECT event_id FROM memory_capture_batch_members WHERE batch_id=? AND ordinal=?',
                            (batch_id,i)).fetchone()[0]!=event:
                raise ValueError('batch receipt belongs to another raw event')
            # No N copies of possibly large status sections.
            receipts.append({'event':result['event'],'delivery':result['delivery']})
        return {'batch_id':batch_id,'receipts':receipts}


def pending(db):
    return (batch_table_exists(db) and db.execute(
        "SELECT 1 FROM memory_capture_batches WHERE state='pending' LIMIT 1").fetchone() is not None)


def _session_scope(db, *, alias=''):
    if alias not in ('','b.'):
        raise ValueError('Invalid batch table alias')
    from .queue_session_control import read
    from .processing_control import INITIAL
    from .queue_processing_policy import explicit, predicate
    active=explicit(db)
    if active is not None:
        session,session_args=predicate(type(active)(active.mode,active.included_session_ids,active.excluded_session_ids),
                                       session=alias+'session_id',added='NULL')
        added='batch_job.created_at' if any(row[1]=='created_at' for row in db.execute('PRAGMA table_info(memory_capture_jobs)')) else 'NULL'
        time,time_args=predicate(type(active)(added_from=active.added_from,added_through=active.added_through),
                                 session='NULL',added=added)
        if time!='1':
            outer=alias+'batch_id' if alias else 'memory_capture_batches.batch_id'
            session += (" AND NOT EXISTS (SELECT 1 FROM memory_capture_batch_members bm "
                        "LEFT JOIN memory_capture_jobs batch_job ON batch_job.event_id=bm.event_id "
                        f"WHERE bm.batch_id={outer} AND NOT coalesce(({time}),0))")
        return (' AND '+session,(*session_args,*time_args))
    selected,revision=read(db)
    return ('',()) if revision==INITIAL else (' AND '+alias+'session_id IN (SELECT value FROM json_each(?))',(json.dumps(selected),))

def needs_wake(db):
    if not batch_table_exists(db):
        return False
    scope,args=_session_scope(db)
    # Always allow recovery of a previously dispatched batch, even when its
    # session has since been excluded. This does not dispatch any provider work.
    return db.execute("SELECT 1 FROM memory_capture_batches WHERE state='dispatching' "
                      "OR (state='pending'"+scope+") LIMIT 1",args).fetchone() is not None


def fence_interrupted(db):
    if batch_table_exists(db):
        audit.schema(db)
        _retry_schema(db)
        for identity,retry in db.execute(
                "SELECT b.batch_id,r.batch_id FROM memory_capture_batches b "
                "LEFT JOIN memory_capture_batch_retry r ON r.batch_id=b.batch_id "
                "WHERE b.state='dispatching'").fetchall():
            attempt=1 if retry is None else 2
            if audit.published(db,identity,attempt):
                failure=('completion_fence_interrupted',None,None)
            else:
                failure=('dispatch_interrupted',None,None)
                audit.record(db,identity,attempt,'recovery','unknown',fault=failure)
            audit.record(db,identity,attempt,'recovery','blocked',fault=failure)
        db.execute("UPDATE memory_capture_jobs SET status='failed',lease_token=NULL,lease_until=NULL,"
                   "error='Unknown batch provider outcome requires review' WHERE status!='completed' "
                   "AND event_id IN (SELECT m.event_id FROM memory_capture_batch_members m "
                   "JOIN memory_capture_batches b ON b.batch_id=m.batch_id WHERE b.state='dispatching')")
        db.execute("UPDATE memory_capture_batches SET state='blocked',error_code='provider_outcome_unknown' "
                   "WHERE state='dispatching'")



def _retry_schema(db):
    # Keep the existing native table shape: older releases use positional
    # INSERTs and must still be able to take new batches after a rollback.
    db.execute("CREATE TABLE IF NOT EXISTS memory_capture_batch_retry ("
               "batch_id TEXT PRIMARY KEY REFERENCES memory_capture_batches(batch_id) ON DELETE CASCADE,"
               "first_error_code TEXT NOT NULL, receipt_digest TEXT NOT NULL)")


def _claimed_state(db, batch_id):
    row=db.execute("SELECT b.state,b.session_id,b.member_digest,b.stream_id,b.request_digest,r.receipt_digest "
                   "FROM memory_capture_batches b LEFT JOIN memory_capture_batch_retry r "
                   "ON r.batch_id=b.batch_id WHERE b.batch_id=?", (batch_id,)).fetchone()
    return tuple(row) if row is not None else None


def _exact_pending_members(db, batch_id, stream, session, membership, *, initial=False):
    """Read native receipts and verify untouched jobs, in producer order."""
    rows = db.execute("""
        SELECT m.ordinal, m.event_id, r.message_id, d.delivery_seq, j.attempts,
               r.payload
        FROM memory_capture_batch_members m
        LEFT JOIN memory_raw_events e ON e.id=m.event_id
          AND json_extract(e.metadata,'$.capture_batch_id')=m.batch_id
        LEFT JOIN memory_message_receipts r ON r.session_id=?
          AND r.message_id=json_extract(e.metadata,'$.message_id') AND r.event_id=m.event_id
        LEFT JOIN memory_ingest_receipts d ON d.stream_id=? AND d.event_id=e.id
        LEFT JOIN memory_capture_jobs j ON j.id=e.id AND j.event_id=e.id
          AND (j.status='pending' OR (? AND j.status='waiting_model'))
          AND j.phase='extract' AND j.extracted_ids='[]'
          AND j.lease_token IS NULL AND j.lease_until IS NULL AND j.waiting_model=0
        WHERE m.batch_id=? ORDER BY m.ordinal
    """, (session,stream,initial,batch_id)).fetchall()
    if not rows or any(row[0]!=i or any(value is None for value in row)
                       or row[3]!=rows[0][3]+i for i,row in enumerate(rows)):
        return None
    if digest([row[2] for row in rows]) != membership:
        return None
    # _cancel_source resets availability to now after the rollback. The
    # durable reply payload is compared by fingerprint only, never logged.
    return tuple((row[1],row[2],row[3],row[4],digest(row[5])) for row in rows)


def run_next(config, store, is_pausing, *, capture_cycle=None):
    """Use the existing exclusive worker. Unknown interrupted provider outcome is never retried."""
    if is_pausing():
        return False
    from .processing_control import paused as processing_paused
    from .thought_processing import TracedThoughtWorker
    with store.transaction(write=True) as db:
        if processing_paused(db) or not batch_table_exists(db):
            return False
        scope,args=_session_scope(db,alias='b.')
        _retry_schema(db)
        audit.schema(db)
        batch=db.execute("SELECT b.batch_id,b.session_id,b.member_digest,b.stream_id,b.request_digest,r.receipt_digest "
                         "FROM memory_capture_batches b LEFT JOIN memory_capture_batch_retry r "
                         "ON r.batch_id=b.batch_id WHERE b.state='pending'"+scope+" ORDER BY b.rowid LIMIT 1",args).fetchone()
        if batch is None:
            return False
        batch_id,session,membership,stream,request,retry_receipt=batch
        identity=(stream,session,membership,request)
        attempt=1 if retry_receipt is None else 2
        receipt_snapshot=_exact_pending_members(db,batch_id,stream,session,membership,initial=retry_receipt is None)
        if (receipt_snapshot is None
                or (retry_receipt is not None and retry_receipt != digest((identity,receipt_snapshot)))):
            db.execute("UPDATE memory_capture_batches SET state='blocked',error_code='batch_receipt_fence_invalid' "
                       "WHERE batch_id=?", (batch_id,))
            failure=('receipt_fence_invalid',None,None)
            audit.record(db,batch_id,attempt,'admission','rejected',fault=failure)
            audit.record(db,batch_id,attempt,'admission','blocked',fault=failure)
            return True
        # A crash before a positively confirmed rollback (including after
        # taking the retry dispatch permit) remains unknown and is fenced.
        db.execute("UPDATE memory_capture_batches SET state='dispatching' WHERE batch_id=? AND state='pending'",
                   (batch_id,))
        audit.record(db,batch_id,attempt,'dispatch','started')
        event_ids=[row[0] for row in receipt_snapshot]
    state,code='blocked','provider_outcome_or_review_unconfirmed'
    failure=('model_unconfirmed',None,None)
    with audit.bind_attempt(batch_id,attempt) as diagnostic:
        try:
            if capture_cycle is None and config.capture_app_server_roles:
                from .capture_app_server_entry import configured_capture_cycle
                capture_cycle = configured_capture_cycle(config)
            current=config.service(store)
            worker=TracedThoughtWorker(current.queue,current.engine,lock_owned=True,
                                        processing_session_ids=(session,),is_pausing=is_pausing,
                                        capture_cycle=capture_cycle,
                                        context_limit=config.conversation_context_limit)
            worker.process_source_group(event_ids,len(event_ids),capture_batch_id=batch_id)
            if event_ids and all(current.queue.get(e).status=='completed' for e in event_ids):
                state,code='completed',None
        except _LocalAtomicWriteConflict:
            # The outer write transaction and the worker's member-lease cleanup
            # have both unwound. A failure in either would mask this signal.
            code=_WRITE_CONFLICT_CODE
        except Exception as exc:
            # The group trace already keeps stage/call outcome. No bodies or arbitrary
            # exception text in group state or automatic per-message fallback.
            code='batch_'+type(exc).__name__[:70]
            failure=diagnostic.save_fault or audit.classify(exc)
    with store.transaction(write=True) as db:
        expected=('dispatching',session,membership,stream,request,retry_receipt)
        actual=_claimed_state(db,batch_id)
        committed=audit.published(db,batch_id,attempt)
        if actual is not None and actual[0]=='completed' and actual[1:]==expected[1:]:
            if not committed:
                audit.record(db,batch_id,attempt,'save','published')
            return True
        if actual!=expected:
            # The scoped writer can atomically set completed with the member
            # receipts. Never overwrite a committed or externally fenced batch.
            return True
        if committed:
            if state!='completed':
                failure=('completion_fence_interrupted',None,None)
        elif code==_WRITE_CONFLICT_CODE:
            failure=diagnostic.save_fault or ('version_conflict',None,None)
            audit.record(db,batch_id,attempt,'save','rolled_back',fault=failure)
        elif state=='completed':
            audit.record(db,batch_id,attempt,'save','published')
        else:
            uncertain=failure[0] in ('storage_unconfirmed','model_unconfirmed','provider_unavailable','internal_error')
            audit.record(db,batch_id,attempt,diagnostic.stage,'unknown' if uncertain else 'rejected',fault=failure)
        if not committed and code==_WRITE_CONFLICT_CODE and retry_receipt is None:
            if _exact_pending_members(db,batch_id,stream,session,membership)==receipt_snapshot:
                db.execute("INSERT INTO memory_capture_batch_retry VALUES (?,?,?)",
                           (batch_id,code,digest((identity,receipt_snapshot))))
                db.execute("UPDATE memory_capture_batches SET state='pending',error_code=? "
                           "WHERE batch_id=? AND state='dispatching'", (code,batch_id))
                audit.record(db,batch_id,attempt,'finalize','requeued',fault=failure)
                return True
            code='atomic_rollback_receipt_fence_invalid'
            failure=('receipt_fence_invalid',None,None)
        elif not committed and code==_WRITE_CONFLICT_CODE:
            failure=('retry_exhausted',None,None)
        db.execute('UPDATE memory_capture_batches SET state=?,error_code=? WHERE batch_id=? AND state=?',
                   (state,code,batch_id,'dispatching'))
        if state=='blocked':
            audit.record(db,batch_id,attempt,'finalize','blocked',fault=failure)
            db.execute("UPDATE memory_capture_jobs SET status='failed',lease_token=NULL,lease_until=NULL,"
                       "error='Atomic source batch requires manual review' WHERE status!='completed' "
                       "AND event_id IN (SELECT event_id FROM memory_capture_batch_members WHERE batch_id=?)",
                       (batch_id,))
    return True

