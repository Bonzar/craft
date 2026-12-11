"""Owner-selected atomic recovery for one already-admitted, uncommitted batch."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import re

from . import database_clear, processing_control
from .capture_batch import batch_table_exists, digest

BATCH = re.compile(r'[0-9a-f]{64}\Z')
# A phase is not a transport outcome: review/coverage may lose a provider ACK.
# New phase-only, transport-unknown and crash-fenced outcomes all fail closed.
LEGACY_CODE = 'batch_ModelError'
LEGACY_CONFIRMATION = 'ПОВТОРИТЬ TEST С НЕИЗВЕСТНОЙ ФАЗОЙ'


def _safe_hash(value):
    return sha256(json.dumps(value,ensure_ascii=True,separators=(',',':')).encode()).hexdigest()


def _exists(db,name):
    return db.execute('SELECT 1 FROM sqlite_schema WHERE type=\'table\' AND name=?',(name,)).fetchone() is not None


def _before(db, stage, binding, batch_id):
    if stage!='test' or type(batch_id) is not str or not BATCH.fullmatch(batch_id):
        raise ValueError('invalid recovery scope')
    paused,pause_revision=processing_control.read_control(db)
    if not paused or not batch_table_exists(db):
        raise processing_control.Conflict('pause and drain first')
    if db.execute("SELECT 1 FROM memory_capture_batches WHERE state='dispatching' LIMIT 1").fetchone():
        raise processing_control.Conflict('capture dispatch in progress')
    # Independent interactive/maintenance work must not race a replay preflight.
    for table in ('memory_capture_jobs','memory_thought_work','memory_interactive_queries','memory_query_jobs','memory_refresh_jobs'):
        if _exists(db,table):
            columns={row[1] for row in db.execute('PRAGMA table_info('+table+')')}
            checks=([ "status='running'" ] if 'status' in columns else [])
            checks+=([ "state='running'" ] if 'state' in columns else [])
            checks+=([ 'lease_token IS NOT NULL' ] if 'lease_token' in columns else [])
            if checks and db.execute('SELECT 1 FROM '+table+' WHERE '+' OR '.join(checks)+' LIMIT 1').fetchone():
                raise processing_control.Conflict('processing work remains active')
    batch=db.execute(
        'SELECT stream_id,session_id,member_digest,request_digest,state,error_code '
        'FROM memory_capture_batches WHERE batch_id=?',(batch_id,)).fetchone()
    if batch is None or batch[4]!='blocked' or batch[5] != LEGACY_CODE:
        raise processing_control.Conflict('batch not eligible for explicit owner recovery')
    stream=db.execute('SELECT epoch,session_id,revision FROM memory_ingest_streams WHERE stream_id=?',(batch[0],)).fetchone()
    if not stream or stream[1]!=batch[1]:
        raise processing_control.Conflict('original stream missing')
    rows=db.execute("""SELECT m.ordinal,e.id,e.prompt,j.id,j.status,j.phase,j.attempts,
                    j.updated_at,j.available_at,j.waiting_model,j.lease_token,j.lease_until,
                    j.extracted_ids,r.delivery_seq,json_extract(e.metadata,'$.message_id'),
                    json_extract(e.metadata,'$.capture_batch_id'),e.session_id,e.scope
                    FROM memory_capture_batch_members m
                    LEFT JOIN memory_raw_events e ON e.id=m.event_id
                    LEFT JOIN memory_capture_jobs j ON j.event_id=m.event_id
                    LEFT JOIN memory_ingest_receipts r ON r.stream_id=? AND r.event_id=m.event_id
                    WHERE m.batch_id=? ORDER BY m.ordinal""",(batch[0],batch_id)).fetchall()
    if (not rows or len(rows)>128 or [r[0] for r in rows]!=list(range(len(rows)))
            or any(r[1] is None or r[3] is None or tuple(r[4:6])!=('failed','extract')
                   or r[10] is not None or r[11] is not None or r[12]!='[]' or r[13] is None
                   or r[14] is None or r[15]!=batch_id or r[16]!=batch[1] for r in rows)
            or len({r[17] for r in rows})!=1
            or digest([r[14] for r in rows])!=batch[2]
            or any(b[13]!=a[13]+1 for a,b in zip(rows,rows[1:]))):
        raise processing_control.Conflict('original batch receipts or jobs changed')
    ids=[r[1] for r in rows]
    slots=','.join('?' for _ in ids)
    for table,column in (('memory_ingest_retired_receipts','event_id'),
                         ('memory_extraction_runs','event_id'),
                         ('memory_source_generation_events','event_id'),
                         ('memory_thought_repeat_sources','event_id')):
        if _exists(db,table) and db.execute('SELECT 1 FROM '+table+' WHERE '+column+' IN ('+slots+') LIMIT 1',ids).fetchone():
            raise processing_control.Conflict('batch has published or retired sources')
    if (_exists(db,'memory_thought_versions') and db.execute(
            "SELECT 1 FROM memory_thought_versions v WHERE json_extract(v.payload,'$.origin.event_id') IN ("+slots+
            ") OR EXISTS(SELECT 1 FROM json_each(v.payload,'$.bases') b WHERE json_extract(b.value,'$.event_id') IN ("+
            slots+")) LIMIT 1",ids+ids).fetchone()):
        raise processing_control.Conflict('batch has published provenance')
    generation=database_clear.revision(db)
    if (_exists(db,'memory_capture_batch_recovery_audit') and db.execute(
            'SELECT 1 FROM memory_capture_batch_recovery_audit WHERE batch_id=? AND generation=? LIMIT 1',
            (batch_id,generation)).fetchone()):
        raise processing_control.Conflict('legacy recovery already attempted in this generation')
    revision=_safe_hash(['owner-source-batch-recovery/v1',stage,binding,generation,pause_revision,batch_id,
                        list(batch),list(stream),[list(row) for row in rows]])[:32]
    return ({'stage':stage,'batch_id':batch_id,'reason':batch[5],'expected_members':len(rows),
             'generation':generation,'revision':revision,'outcome_proof':'legacy_phase_unknown',
             'legacy_ack_required':True},rows)


def prepare(db, *, stage, binding, batch_id):
    return _before(db,stage,binding,batch_id)[0]


def commit(db, *, stage, binding, batch_id, expected_revision, acknowledge_legacy_unknown=False):
    if not db.in_transaction:
        raise ValueError('recovery requires a serialized owner transaction')
    if acknowledge_legacy_unknown is not True:
        raise processing_control.Conflict('explicit legacy uncertainty acknowledgement required')
    state,rows=_before(db,stage,binding,batch_id)
    if expected_revision!=state['revision']:
        raise processing_control.Conflict('batch changed since owner review')
    for row in rows:
        if db.execute("UPDATE memory_capture_jobs SET status='waiting_model',waiting_model=1,error=NULL "
                      "WHERE id=? AND status='failed' AND updated_at=? AND attempts=?",
                      (row[3],row[7],row[6])).rowcount!=1:
            raise processing_control.Conflict('source job changed')
    if db.execute("UPDATE memory_capture_batches SET state='pending',error_code=NULL WHERE batch_id=? AND state='blocked'",
                  (batch_id,)).rowcount!=1:
        raise processing_control.Conflict('batch changed')
    db.execute("""CREATE TABLE IF NOT EXISTS memory_capture_batch_recovery_audit (
        revision TEXT PRIMARY KEY, batch_id TEXT NOT NULL, generation TEXT NOT NULL,
        reason TEXT NOT NULL, members INTEGER NOT NULL, recorded_at TEXT NOT NULL)""")
    db.execute("INSERT INTO memory_capture_batch_recovery_audit VALUES (?,?,?,?,?,?)",
               (state['revision'],batch_id,state['generation'],state['reason'],
                state['expected_members'],datetime.now(timezone.utc).isoformat(timespec='microseconds')))
    return state|{'requeued':True,'paused':True}
