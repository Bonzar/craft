"""Round-trip a native synthetic SQLite snapshot through an isolated PG72 fixture."""
import argparse
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

from psycopg import connect, sql

SCHEMA = 'pg72_data_test'
DATABASE = 'assertion_pg72_migration_fixture'
TABLE = 'pg72_sqlite_rehearsal'


@dataclass(frozen=True)
class Mapping:
    table: str
    columns: tuple[str, ...]
    projection: str | None = None


def _mapping(table, columns, projection=None):
    return Mapping('memory_' + table, tuple(columns.split()), projection)


MAPPINGS = (
    _mapping('raw_events', 'id session_id turn_id prompt actor source scope recorded_at metadata'),
    _mapping('private_producer_positions', 'event_id session_id position',
             'SELECT p.event_id,e.session_id,p.position FROM memory_event_positions p JOIN memory_raw_events e ON e.id=p.event_id'),
    _mapping('source_order', 'event_id',
             'SELECT id FROM memory_raw_events ORDER BY rowid'),
    _mapping('ingest_streams', 'stream_id producer_id session_id epoch acked_through lifecycle last_seen_at lease_until'),
    _mapping('ingest_receipts', 'stream_id delivery_seq event_id received_at'),
    _mapping('message_receipts', 'session_id message_id payload event_id'),
    _mapping('capture_jobs', 'id event_id status phase updated_at available_at created_at attempts error lease_token lease_until extracted_ids'),
    _mapping('capture_batches', 'batch_id stream_id session_id member_digest request_digest state error_code'),
    _mapping('capture_batch_members', 'batch_id ordinal event_id'),
    _mapping('thoughts', 'id current_version'),
    _mapping('thought_versions', 'thought_id version payload content_hash'),
    _mapping('graph_write_identities', 'thought_id', 'SELECT id FROM memory_thoughts'),
    _mapping('thought_links', 'id source_id source_version target_id target_version payload'),
    _mapping('thought_dependencies', 'dependent_id dependency_id dependency_version'),
    _mapping('thought_fts', 'thought_id text question'),
    _mapping('interactive_queries', 'id request_key arguments state result created version_conflicts retry_after'),
    _mapping('thought_work', 'thought_id desired_version completed_version status attempts available_at lease_token '
             'lease_until error action desired_generation completed_generation claimed_generation'),
    _mapping('thought_work_causes', 'thought_id cause generation added_at'),
    _mapping('thought_cause_sessions', 'thought_id cause session_id'),
)
NATIVE_TIMESTAMPS = {
    'memory_ingest_streams': ('last_seen_at', 'lease_until'),
    'memory_thought_work': ('available_at', 'lease_until'),
    'memory_thought_work_causes': ('added_at',),
}


def read_snapshot(source):
    """Read SQLite with its WAL, then freeze the snapshot independently of the input."""
    with closing(sqlite3.connect(source.resolve(strict=True).as_uri() + '?mode=ro', uri=True)) as db:
        with closing(sqlite3.connect(':memory:')) as snapshot:
            db.backup(snapshot)
            if snapshot.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise ValueError('invalid synthetic SQLite snapshot')
            rows = {}
            for item in MAPPINGS:
                query = item.projection or f"SELECT {','.join(item.columns)} FROM {item.table}"
                rows[item.table] = snapshot.execute(query).fetchall()
            if (not rows['memory_raw_events'] or not rows['memory_ingest_receipts']
                    or any(row[1] is None or row[9] is not None or row[10] is not None
                           or row[2] in ('running', 'dispatching') for row in rows['memory_capture_jobs'])
                    or any(row[5] == 'dispatching' for row in rows['memory_capture_batches'])
                    or any(row[3] == 'running' for row in rows['memory_interactive_queries'])
                    or any(row[3] == 'running' or row[6] is not None or row[7] is not None
                           for row in rows['memory_thought_work'])):
                raise ValueError('fixture requires receipts and quiescent source and batch jobs')
            if any(not row[1].startswith('synthetic-pg72-') for row in rows['memory_raw_events']):
                raise ValueError('only the dedicated synthetic fixture is allowed')
            return snapshot.serialize(), rows


def table(name):
    return sql.Identifier(SCHEMA, name)


def check_projection(db, expected):
    """Verify native reads, including stable identities, graph versions and intake order."""
    for item in MAPPINGS:
        columns = sql.SQL(',').join(map(sql.Identifier, item.columns))
        select = sql.SQL('SELECT {} FROM {}').format(columns, table(item.table))
        if item.table == 'memory_source_order':
            select += sql.SQL(' ORDER BY intake_ordinal')
        actual = db.execute(select).fetchall()
        wanted = expected[item.table]
        # Preserve original lexical values in the snapshot; compare instants
        # where the corresponding native column uses timestamptz.
        timestamp_columns = NATIVE_TIMESTAMPS.get(item.table, ())
        if timestamp_columns:
            wanted = [tuple(datetime.fromisoformat(value) if value is not None and col in timestamp_columns else value
                            for col, value in zip(item.columns,row,strict=True)) for row in wanted]
        if item.table != 'memory_source_order':
            actual, wanted = sorted(actual, key=repr), sorted(wanted, key=repr)
        if actual != wanted:
            raise ValueError('native projection differs: ' + item.table)


def migrate(db, image, rows, *, inject_failure=False):
    digest = sha256(image).hexdigest()
    with db.transaction():
        who, local, ready = db.execute(f"""SELECT current_database(), inet_server_addr() IS NULL,
            (SELECT max(version) FROM {SCHEMA}.memory_base_pg_migrations)""").fetchone()
        if (who, local, ready) != (DATABASE, True, 72):
            raise ValueError('expected isolated Unix-socket PG72 fixture')
        db.execute('SET LOCAL ROLE pg72_setup_test')
        db.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (TABLE,))
        db.execute(sql.SQL('CREATE TABLE IF NOT EXISTS {} (singleton integer PRIMARY KEY CHECK(singleton=1), '
                           'digest text NOT NULL, rollback_image bytea NOT NULL)').format(table(TABLE)))
        prior = db.execute(sql.SQL('SELECT digest,rollback_image FROM {}').format(table(TABLE))).fetchone()
        if prior is not None:
            if prior[0] != digest or bytes(prior[1]) != image:
                raise ValueError('a different snapshot already owns the target fixture')
            check_projection(db, rows)
            return 'replayed'
        for item in MAPPINGS:
            if db.execute(sql.SQL('SELECT EXISTS(SELECT 1 FROM {})').format(table(item.table))).fetchone()[0]:
                raise ValueError('native target is not empty: ' + item.table)
            columns = sql.SQL(',').join(map(sql.Identifier, item.columns))
            values = sql.SQL(',').join(sql.Placeholder() for _ in item.columns)
            insert = sql.SQL('INSERT INTO {} ({}) VALUES ({})').format(table(item.table), columns, values)
            with db.cursor() as cursor:
                cursor.executemany(insert, rows[item.table])
                if item.table == 'memory_ingest_streams':
                    # Initial insert uses the ordinary presence trigger. Restore
                    # the historical heartbeat under the normal lease constraint.
                    cursor.executemany(sql.SQL('UPDATE {} SET lifecycle=%s,last_seen_at=%s,lease_until=%s '
                                               'WHERE stream_id=%s').format(table(item.table)),
                                       [(*row[5:], row[0]) for row in rows[item.table]])
        check_projection(db, rows)
        db.execute(sql.SQL('INSERT INTO {} VALUES (1,%s,%s)').format(table(TABLE)), (digest, image))
        if inject_failure:
            raise RuntimeError('injected crash before commit')
    return 'installed'


def restore(db, destination, digest):
    expected, image = db.execute(sql.SQL('SELECT digest,rollback_image FROM {}').format(table(TABLE))).fetchone()
    if expected != digest or sha256(image).hexdigest() != digest:
        raise ValueError('rollback snapshot digest differs')
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as output:
        output.write(image)
        output.flush()
        os.fsync(output.fileno())


def run(source, socket, restored):
    image, rows = read_snapshot(source)
    digest = sha256(image).hexdigest()
    with connect(host=socket, dbname=DATABASE, user='postgres', autocommit=True) as db:
        try:
            migrate(db, image, rows, inject_failure=True)
        except RuntimeError as error:
            if str(error) != 'injected crash before commit':
                raise
        else:
            raise AssertionError('fault was not observed')
        empty = {name: [] for name in rows}
        check_projection(db, empty)
        if db.execute('SELECT to_regclass(%s)', (f'{SCHEMA}.{TABLE}',)).fetchone()[0] is not None:
            raise AssertionError('rollback exposed a migration receipt')
        if migrate(db, image, rows) != 'installed' or migrate(db, image, rows) != 'replayed':
            raise AssertionError('retry or exact replay diverged')
        try:
            migrate(db, image+b'different fixture', rows)
        except ValueError as error:
            if str(error) != 'a different snapshot already owns the target fixture':
                raise
        else:
            raise AssertionError('a different snapshot was treated as an exact replay')
        check_projection(db, rows)
        restore(db, restored, digest)
    if restored.read_bytes() != image or read_snapshot(restored)[1] != rows:
        raise AssertionError('offline rollback lost native SQLite state')
    if read_snapshot(source)[1] != rows:
        raise AssertionError('source SQLite changed during migration')
    return dict(snapshot_sha256=digest, native_rows={name:len(values) for name, values in rows.items()},
                injected_fault_rolled_back=True, exact_repeat=True, rollback_image_restored=True,
                different_snapshot_refused=True, source_unchanged=True, cutover_authorized=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('restored', type=Path)
    parser.add_argument('--socket', required=True, type=Path)
    args = parser.parse_args()
    if not args.socket.is_absolute():
        parser.error('absolute isolated Unix socket directory required')
    print(json.dumps(run(args.source, str(args.socket), args.restored), sort_keys=True))
