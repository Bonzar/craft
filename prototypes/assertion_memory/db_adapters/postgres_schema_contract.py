"""Read-only compatibility check for a reviewed *subset* of PostgreSQL ports.

Provisioning is a separate operator step. This module does not create, migrate,
grant, revoke, erase or enable the database.
"""
from contextlib import closing
from dataclasses import dataclass
import re

SCHEMA_VERSION=1
ADAPTER_VERSION='base-pg-core-contract-v1'
GRANT_INTERFACE='verified-machine-stream-grants-v1'
RETIREMENT_INTERFACE='exact-source-and-graph-tombstones-v1'
MARKER='memory_base_pg_contract'


@dataclass(frozen=True)
class TableContract:
    columns: tuple
    keys: tuple


def _table(columns, *keys):
    return TableContract(tuple(columns.split()),keys)


# Only relations with covered core semantics. The unused remainder of the
# runtime is explicitly not certified by this manifest.
TABLES={
    MARKER:_table('singleton:integer schema_version:integer adapter_version:text stage:text grant_interface:text retirement_interface:text',
                  ('p',('singleton',))),
    'memory_thoughts':_table('id:text current_version:integer',('p',('id',))),
    'memory_thought_versions':_table('thought_id:text version:integer payload:text content_hash:text',
                                     ('p',('thought_id','version'))),
    'memory_graph_write_identities':_table('thought_id:text',('p',('thought_id',))),
    'memory_thought_aliases':_table('alias_id:text canonical_id:text alias_version:integer merged_version:integer',
                                    ('p',('alias_id',))),
    'memory_thought_retirements':_table('thought_id:text version:integer reason:text proof:text retired_at:text'),
    'memory_raw_events':_table('id:text session_id:text turn_id:text prompt:text actor:text source:text scope:text recorded_at:text metadata:text',
                                ('p',('id',))),
    'memory_source_order':_table('event_id:text intake_ordinal:bigint',
                                ('p',('event_id',)),('u',('intake_ordinal',))),
    'memory_ingest_streams':_table('stream_id:text producer_id:text session_id:text epoch:text',
                                  ('p',('stream_id',))),
    'memory_ingest_principal_grants':_table('stage:text principal_selector:text producer_id:text session_id:text stream_id:text epoch:text active:boolean',
                                            ('p',('stage','principal_selector','stream_id'))),
    'memory_ingest_receipts':_table('stream_id:text delivery_seq:integer event_id:text received_at:text',
                                    ('p',('stream_id','delivery_seq')),('u',('stream_id','event_id'))),
    'memory_ingest_retired_receipts':_table('stream_id:text delivery_seq:integer event_id:text received_at:text',
                                            ('p',('stream_id','delivery_seq')),('u',('stream_id','event_id'))),
    'memory_processing_control':_table('singleton:integer paused:integer revision:text',('p',('singleton',))),
    'memory_queue_processing_policy':_table('singleton:integer document:text revision:text',('p',('singleton',))),
    'memory_capture_batches':_table('batch_id:text stream_id:text session_id:text member_digest:text request_digest:text state:text',
                                    ('p',('batch_id',))),
    'memory_capture_batch_members':_table('batch_id:text ordinal:integer event_id:text',
                                         ('p',('batch_id','ordinal')),('u',('event_id',))),
    'memory_database_clear_replay_fence':_table('digest:bytea',('p',('digest',))),
    'memory_database_clear_stream_transitions':_table('successor_digest:bytea ready:integer',('p',('successor_digest',))),
    'memory_thought_work':_table('thought_id:text desired_generation:bigint completed_generation:bigint claimed_generation:bigint lease_token:text',
                                 ('p',('thought_id',))),
}


class IncompatiblePostgres(RuntimeError):
    """Sanitized error suitable for startup status."""


@dataclass(frozen=True)
class CompatibilityReceipt:
    schema_version: int
    adapter_version: str
    stage: str
    core_only: bool=True


_COLUMNS = """SELECT r.relname,a.attname,pg_catalog.format_type(a.atttypid,a.atttypmod),
                     a.attnotnull,r.relkind,r.relpersistence
    FROM pg_catalog.pg_class r JOIN pg_catalog.pg_namespace s ON s.oid=r.relnamespace
    JOIN pg_catalog.pg_attribute a ON a.attrelid=r.oid
    WHERE s.nspname=%s AND r.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped"""
_KEYS = """SELECT r.relname,k.contype, ARRAY(SELECT a.attname::text
    FROM unnest(k.conkey) WITH ORDINALITY AS att(num,pos)
    JOIN pg_catalog.pg_attribute a ON a.attrelid=r.oid AND a.attnum=att.num ORDER BY att.pos)
    FROM pg_catalog.pg_constraint k JOIN pg_catalog.pg_class r ON r.oid=k.conrelid
    JOIN pg_catalog.pg_namespace s ON s.oid=r.relnamespace
    WHERE s.nspname=%s AND r.relname=ANY(%s) AND k.contype IN ('p','u')
    AND k.convalidated AND NOT k.condeferrable"""


def verify_core_schema(connect, *, schema, stage):
    """The supplied DSN/role comes from trusted deployment configuration only."""
    if (not isinstance(schema,str) or not re.fullmatch(r'[a-z_][a-z_0-9]{0,62}',schema)
            or schema.startswith('pg_') or schema=='information_schema' or stage not in ('test','prod')):
        raise IncompatiblePostgres('invalid PostgreSQL deployment scope')
    try:
        with closing(connect()) as db, db.cursor() as cursor:
            if not db.autocommit:
                raise IncompatiblePostgres('expected an isolated verification connection')
            cursor.execute('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
            try:
                cursor.execute(_COLUMNS,(schema,list(TABLES)))
                columns={(r,a):(t,n,k,p) for r,a,t,n,k,p in cursor.fetchall()}
                cursor.execute(_KEYS,(schema,list(TABLES)))
                keys={(r,k,tuple(a)) for r,k,a in cursor.fetchall()}
                for name,contract in TABLES.items():
                    for column in contract.columns:
                        field,kind=column.split(':')
                        got=columns.get((name,field))
                        if (got is None or got[0]!=kind or got[2:]!=('r','p')
                                or (name==MARKER or (name,field)==('memory_ingest_principal_grants','active')) and not got[1]):
                            raise IncompatiblePostgres('incompatible PostgreSQL core relation: '+name)
                    if any((name,k,a) not in keys for k,a in contract.keys):
                        raise IncompatiblePostgres('incompatible PostgreSQL core constraint: '+name)
                # Qualified schema validated above; no reliance on caller search_path.
                cursor.execute(f'SELECT singleton,schema_version,adapter_version,stage,grant_interface,retirement_interface '
                               f'FROM "{schema}"."{MARKER}" LIMIT 2')
                if cursor.fetchall()!=[(1,SCHEMA_VERSION,ADAPTER_VERSION,stage,GRANT_INTERFACE,RETIREMENT_INTERFACE)]:
                    raise IncompatiblePostgres('incompatible PostgreSQL adapter, stage or authority version')
            finally:
                cursor.execute('ROLLBACK')
    except IncompatiblePostgres:
        raise
    except Exception:
        raise IncompatiblePostgres('PostgreSQL core schema could not be verified') from None
    return CompatibilityReceipt(SCHEMA_VERSION,ADAPTER_VERSION,stage)


# Append-only review manifest; legacy core verifier above stays strict.
_WIDE_COLUMNS={
 'memory_ingest_streams':{'acked_through':'bigint'},
 'memory_ingest_receipts':{'delivery_seq':'bigint'},
 'memory_private_capture_admissions':{'delivery_seq':'bigint'},
 'memory_private_producer_report':{'stream_id':'text','principal_selector':'text','epoch':'text',
     'report_seq':'bigint','reported_observed_seq':'bigint','scan_state':'text',
     'gap_count':'bigint','reported_at':'timestamp with time zone'},
}
_WIDE_CHECKS={
 ('memory_ingest_streams','pg48_ack_canonical'):('acked_through',0),
 ('memory_ingest_receipts','pg48_receipt_canonical'):('delivery_seq',1),
 ('memory_private_capture_admissions','pg48_admission_canonical'):('delivery_seq',1),
}
_WIDE_KEYS={('memory_ingest_streams','p',('stream_id',)),
 ('memory_ingest_receipts','p',('stream_id','delivery_seq')),
 ('memory_ingest_receipts','u',('stream_id','event_id')),
 ('memory_private_capture_admissions','p',('batch_id',)),
 ('memory_private_producer_report','p',('stream_id',))}


def verify_wide_ingest_review(cursor,schema):
    """Prove exact permanent columns, validated keys and bounded ranges."""
    cursor.execute(_COLUMNS,(schema,list(_WIDE_COLUMNS)))
    columns={(rel,col):(kind,not_null,rel_kind,persistence)
        for rel,col,kind,not_null,rel_kind,persistence in cursor.fetchall()}
    if any(columns.get((rel,col))!=(kind,True,'r','p')
           for rel,fields in _WIDE_COLUMNS.items() for col,kind in fields.items()):
        raise IncompatiblePostgres('wide ingest manifest type differs')
    cursor.execute(_KEYS,(schema,list(_WIDE_COLUMNS)))
    keys={(rel,kind,tuple(cols)) for rel,kind,cols in cursor.fetchall()}
    if not _WIDE_KEYS<=keys:
        raise IncompatiblePostgres('wide ingest manifest keys differ')
    cursor.execute("""SELECT t.relname,c.conname,pg_get_constraintdef(c.oid)
        FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid
        JOIN pg_namespace n ON n.oid=t.relnamespace
        WHERE n.nspname=%s AND t.relname=ANY(%s) AND c.convalidated AND c.contype='c'""",
        (schema,list(_WIDE_COLUMNS)))
    checks={(rel,name):re.sub(r"[\s()']|::bigint",'',expr) for rel,name,expr in cursor.fetchall()}
    if any(checks.get(key)!=f'CHECK{col}>={lower}AND{col}<=9007199254740991'
           for key,(col,lower) in _WIDE_CHECKS.items()):
        raise IncompatiblePostgres('wide ingest manifest canonical bounds differ')
