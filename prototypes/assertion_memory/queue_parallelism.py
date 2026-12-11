"""Durable per-lane worker limits. Edits change admission, not existing claims."""
import re
from uuid import uuid4

from .processing_control import Conflict

LANE_CAPACITY = 50
DEFAULTS = dict.fromkeys(('questions', 'utterances', 'links'), LANE_CAPACITY)
# The browser transports these values as JSON Numbers; only exact integers round trip.
MAX_SAFE_JSON_INTEGER = (1 << 53) - 1
MAXIMUMS = None
LEGACY_MAXIMUMS = {'questions': 8, 'utterances': 4, 'links': 4}
INITIAL = '0' * 32
REVISION = re.compile(r'[0-9a-f]{32}\Z')
TABLE = 'memory_queue_parallelism_v2'
LEGACY_TABLE = 'memory_queue_parallelism'
PATH = '/api/v1/queue-parallelism'


def validate_limits(limits):
    if (type(limits) is not dict or set(limits) != set(DEFAULTS)
            or any(type(n) is not int or not 1 <= n <= MAX_SAFE_JSON_INTEGER for n in limits.values())):
        raise ValueError('Queue limits must be positive, exactly representable JSON integers')
    return dict(limits)


def validate_wire_maximums(maximums, limits):
    # Accept responses from a previous Base during a rolling update.
    if maximums is not None and (
            maximums != LEGACY_MAXIMUMS or
            any(limits[lane] > maximums[lane] for lane in DEFAULTS)):
        raise ValueError('Invalid queue maximums')


def _exists(db, table):
    return db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',
                      ('table', table)).fetchone() is not None


def read_limits(db):
    table = TABLE if _exists(db, TABLE) else LEGACY_TABLE
    if table == LEGACY_TABLE and not _exists(db, LEGACY_TABLE):
        return {**DEFAULTS, 'revision': INITIAL}
    row = db.execute(
        f'SELECT questions,utterances,links,revision FROM {table} WHERE singleton=1'
    ).fetchone()
    if row is None or any(type(n) is not int or not 1 <= n <= MAX_SAFE_JSON_INTEGER for n in row[:3]):
        raise ValueError('Invalid saved queue limits')
    if not isinstance(row[3], str) or not REVISION.fullmatch(row[3]):
        raise ValueError('Invalid queue limit revision')
    return {**dict(zip(DEFAULTS, row[:3])), 'revision': row[3]}


def set_limits(db, *, limits, expected_revision):
    if not db.in_transaction:
        raise ValueError('Queue limits require a serialized write transaction')
    limits = validate_limits(limits)
    if type(expected_revision) is not str or not REVISION.fullmatch(expected_revision):
        raise ValueError('Invalid expected queue limit revision')
    current = read_limits(db)
    if current['revision'] != expected_revision:
        raise Conflict('Queue limits changed')
    if current['revision'] != INITIAL and all(current[k] == limits[k] for k in DEFAULTS):
        return current
    # Older signed releases have capped readers of the original table. Keep
    # that table byte-for-byte unchanged; the v2 owner choice is authoritative
    # on return to a new release after a rollback.
    db.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        questions INTEGER NOT NULL CHECK(questions>0),
        utterances INTEGER NOT NULL CHECK(utterances>0),
        links INTEGER NOT NULL CHECK(links>0),
        revision TEXT NOT NULL)""")
    revision = uuid4().hex
    db.execute(f"""INSERT INTO {TABLE} VALUES(1,?,?,?,?)
        ON CONFLICT(singleton) DO UPDATE SET questions=excluded.questions,
        utterances=excluded.utterances, links=excluded.links, revision=excluded.revision""",
        (limits['questions'], limits['utterances'], limits['links'], revision))
    return {**limits, 'revision': revision}



def processing_capacity(config):
    """Shared pool sizing and live admission for normal Base launchers."""
    import sqlite3
    from contextlib import closing
    from pathlib import Path

    def lane_limit(lane):
        with closing(sqlite3.connect(Path(config.db).resolve().as_uri()+'?mode=ro',
                                     uri=True, timeout=.1)) as reader:
            limits = read_limits(reader)
        if lane == 'source':
            return config.source_workers if limits['revision'] == INITIAL else limits['utterances']
        return limits['links']

    return {'source_workers': config.source_workers, 'maintenance_workers': DEFAULTS['links'],
            'lane_limits': lane_limit}
