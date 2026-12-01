"""Durable per-lane worker limits. Edits change admission, not existing claims."""
import re
from uuid import uuid4

from .processing_control import Conflict

DEFAULTS = {'questions': 4, 'utterances': 2, 'links': 1}
MAXIMUMS = {'questions': 8, 'utterances': 4, 'links': 4}
INITIAL = '0' * 32
REVISION = re.compile(r'[0-9a-f]{32}\Z')
TABLE = 'memory_queue_parallelism'
PATH = '/api/v1/queue-parallelism'


def validate_limits(limits):
    if (type(limits) is not dict or set(limits) != set(DEFAULTS)
            or any(type(n) is not int or not 1 <= n <= MAXIMUMS[k] for k, n in limits.items())):
        raise ValueError('Queue limits must be integers in their admitted ranges')
    return dict(limits)


def read_limits(db):
    present = db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',
                         ('table', TABLE)).fetchone()
    if present is None:
        return {**DEFAULTS, 'revision': INITIAL}
    row = db.execute(
        'SELECT questions,utterances,links,revision FROM memory_queue_parallelism WHERE singleton=1'
    ).fetchone()
    if row is None or any(type(n) is not int or not 1 <= n <= MAXIMUMS[k]
                          for k, n in zip(DEFAULTS, row[:3])):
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
    if all(current[k] == limits[k] for k in DEFAULTS):
        return current
    db.execute("""CREATE TABLE IF NOT EXISTS memory_queue_parallelism (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        questions INTEGER NOT NULL CHECK(questions BETWEEN 1 AND 8),
        utterances INTEGER NOT NULL CHECK(utterances BETWEEN 1 AND 4),
        links INTEGER NOT NULL CHECK(links BETWEEN 1 AND 4),
        revision TEXT NOT NULL)""")
    revision = uuid4().hex
    db.execute("""INSERT INTO memory_queue_parallelism VALUES(1,?,?,?,?)
        ON CONFLICT(singleton) DO UPDATE SET questions=excluded.questions,
        utterances=excluded.utterances, links=excluded.links, revision=excluded.revision""",
        (limits['questions'], limits['utterances'], limits['links'], revision))
    return {**limits, 'revision': revision}
