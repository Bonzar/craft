"""Atomic generic raw batch intake. Members remain individual source events."""
import hashlib
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar

BATCH_ID = re.compile(r'[0-9a-f]{64}')
MAX_MEMBERS = 128
MAX_RAW_CHARACTERS = 256000
OPTIONAL = frozenset(('position','scope','source_message_at','source_message_clock_basis','timezone','artifact_ids','source_context'))
REQUIRED = frozenset(('session_id','message_id','actor_id','role','text','source','delivery'))
_API_AUTHORIZED = ContextVar('capture_batch_api_authorized', default=False)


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


def validated_batch_material(batch_id,messages):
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
    from .source_context import FIELD as context_field, validate as validate_context
    context_size = 0
    for row in messages:
        if context_field in row:
            context = validate_context(row[context_field])
            context_size += len(context.get('image_caption', ''))
    if context_size > MAX_RAW_CHARACTERS:
        raise ValueError('batch captions exceed the cumulative character limit')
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
    return session,scope,stream,epoch,seq,member_digest,request_digest


def capture(service, batch_id, messages):
    """Authorize once; commit the exact envelope and individual source receipts once."""
    if not _API_AUTHORIZED.get():
        raise ValueError('raw batches require the authenticated machine API')
    from .thought_service import ThoughtService
    if not isinstance(service,ThoughtService):
        raise ValueError('raw batches require the canonical thought runtime')
    session,scope,stream,epoch,seq,member_digest,request_digest=validated_batch_material(batch_id,messages)
    members=[row['message_id'] for row in messages]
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


def pending_dispatchable(db):
    if not batch_table_exists(db):
        return None
    scope,args=_session_scope(db,alias='b.')
    # Preserve the ordered context of one session and avoid simultaneous
    # native publications against the same semantic scope. No provider I/O
    # holds this SQLite transaction or occupies the supervisor thread.
    return db.execute("SELECT b.batch_id,b.session_id,b.member_digest FROM memory_capture_batches b "
                      "WHERE b.state='pending'"+scope+" AND NOT EXISTS ("
                      "SELECT 1 FROM memory_capture_batches w WHERE w.state='dispatching' AND ("
                      "w.session_id=b.session_id OR EXISTS ("
                      "SELECT 1 FROM memory_capture_batch_members bm JOIN memory_raw_events be ON be.id=bm.event_id "
                      "JOIN memory_capture_batch_members wm ON wm.batch_id=w.batch_id "
                      "JOIN memory_raw_events we ON we.id=wm.event_id "
                      "WHERE bm.batch_id=b.batch_id AND be.scope=we.scope))) "
                      "ORDER BY b.rowid LIMIT 1",args).fetchone()


def fence_interrupted(db):
    if batch_table_exists(db):
        db.execute("UPDATE memory_capture_jobs SET status='failed',lease_token=NULL,lease_until=NULL,"
                   "error='Unknown batch provider outcome requires review' WHERE status!='completed' "
                   "AND event_id IN (SELECT m.event_id FROM memory_capture_batch_members m "
                   "JOIN memory_capture_batches b ON b.batch_id=m.batch_id WHERE b.state='dispatching')")
        db.execute("UPDATE memory_capture_batches SET state='blocked',error_code='provider_outcome_unknown' "
                   "WHERE state='dispatching'")


@contextmanager
def _batch_transaction(store, boundary):
    """An unsuccessful SQLite transaction cannot reliably write its own audit."""
    try:
        with store.transaction(write=True) as db:
            yield db
    except Exception as error:
        import logging
        from sqlite3 import Error as SQLiteError
        from .model import ModelError
        kind=('storage_error' if isinstance(error,SQLiteError) else
              'unexpected_model_error' if isinstance(error,ModelError) else 'runtime_error')
        logging.getLogger(__name__).warning('source batch boundary=%s kind=%s',boundary,kind)
        raise


def run_next(config, store, is_pausing, *, capture_cycle=None, _native_checked_window=False,
             _private_pg_review=None):
    """Use the existing exclusive worker. Only a local protected no-effect review can use PG."""
    if _private_pg_review is not None:
        from .pg_composed_source_review import ProtectedPGSingleReview
        from .pg_stock_intake_review import ProtectedPGAttributedReview
        from .pg_scoped_update_review_worker import ScopedUpdateReviewWorker
        if (type(_private_pg_review) not in (ProtectedPGSingleReview,ProtectedPGAttributedReview,ScopedUpdateReviewWorker) or config is not None or store is not None
            or capture_cycle is not None or _native_checked_window):
            raise ValueError('protected PG review cannot share a normal runtime binding')
        return _private_pg_review.step(is_pausing)
    if is_pausing():
        return False
    standard_portable = (config._deployment_stage is not None
                     and config.capture_app_server_roles
                     and config.capture_app_server_socket is not None)
    checked = _native_checked_window is True or standard_portable
    from .processing_control import paused as processing_paused
    from .thought_processing import TracedThoughtWorker
    with _batch_transaction(store,'claim_transaction') as db:
        if processing_paused(db) or not batch_table_exists(db):
            return False
        batch=pending_dispatchable(db)
        if batch is None:
            return False
        batch_id,session,membership=batch
        rows=db.execute("SELECT m.event_id,json_extract(e.metadata,'$.message_id') "
                        'FROM memory_capture_batch_members m JOIN memory_raw_events e ON e.id=m.event_id '
                        'WHERE m.batch_id=? ORDER BY m.ordinal',(batch_id,)).fetchall()
        if not rows or digest([row[1] for row in rows])!=membership:
            db.execute("UPDATE memory_capture_batches SET state='blocked',error_code='batch_member_removed' "
                       "WHERE batch_id=?",(batch_id,))
            return True
        # Take the one dispatch permit before provider IO. On crash no other
        # worker can replay this uncertain call; the raw receipt remains durable.
        db.execute("UPDATE memory_capture_batches SET state='dispatching' WHERE batch_id=?",(batch_id,))
        event_ids=[r[0] for r in rows]
    from .batch_attempt_diagnostics import capture_attempt
    with capture_attempt(batch_id) as attempt:
        from .frozen_single_source import source_failure_boundary
        state,code='blocked','batch_source_terminal_unconfirmed'
        try:
            with source_failure_boundary('worker_setup'):
                if capture_cycle is None and config.capture_app_server_roles:
                    from .capture_app_server_entry import configured_capture_cycle
                    capture_cycle = configured_capture_cycle(config)
                current=config.service(store)
                kwargs={}
                if checked:
                    from .native_assertion_check import (native_checked_window_slot,
                                                         supports_native_checked_source_slot)
                    kwargs['_checked_window_slot_factory']=native_checked_window_slot
                    if standard_portable:
                        kwargs['_checked_window_eligibility']=supports_native_checked_source_slot
                worker=TracedThoughtWorker(current.queue,current.engine,lock_owned=True,
                                            processing_session_ids=(session,),is_pausing=is_pausing,
                                            capture_cycle=capture_cycle,
                                            context_limit=config.conversation_context_limit,**kwargs)
            with source_failure_boundary('group_dispatch'):
                worker.process_source_group(event_ids,len(event_ids),capture_batch_id=batch_id)
            with source_failure_boundary('terminal_read'):
                if event_ids and all(current.queue.get(e).status=='completed' for e in event_ids):
                    state,code='completed',None
        except Exception as exc:
            # A runtime boundary is not proof of transport outcome. Keep labels
            # only; never persist exception text or automatically re-dispatch.
            from .model import ModelError
            code=('batch_source_unclassified' if isinstance(exc,ModelError)
                  else 'batch_'+type(exc).__name__[:70])
            from .frozen_single_source import source_batch_failure_phase
            source_phase = source_batch_failure_phase(exc)
            if source_phase is not None:
                code = 'batch_source_' + source_phase
            if checked:
                from .native_assertion_check import checked_window_failure_phase
                phase=checked_window_failure_phase(exc)
                if phase is not None:
                    code='batch_checked_'+phase
            from .batch_failure_reason import batch_failure_code
            code=batch_failure_code(exc) or code
        with _batch_transaction(store,'terminal_transaction') as db:
            db.execute('UPDATE memory_capture_batches SET state=?,error_code=? WHERE batch_id=?',
                       (state,code,batch_id))
            if state=='blocked':
                db.execute("UPDATE memory_capture_jobs SET status='failed',lease_token=NULL,lease_until=NULL,"
                           "error='Atomic source batch requires manual review' WHERE status!='completed' "
                           "AND event_id IN (SELECT event_id FROM memory_capture_batch_members WHERE batch_id=?)",
                           (batch_id,))
        attempt.finish(state,code)
    return True

