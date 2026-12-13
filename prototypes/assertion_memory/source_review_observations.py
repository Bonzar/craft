"""Durable, explicitly unverified source drafts, kept outside the thought graph."""
import json

from .diagnostic_privacy import ProtectedContextError, restricted
from .frozen_single_source import REASONS
from .batch_failure_reason import ADVISORY_REASONS

_REVIEW_LANES = frozenset({'frozen_source', 'native_checked'})
_REASON_CODES = REASONS | frozenset(ADVISORY_REASONS)


def install(db):
    db.execute('''CREATE TABLE IF NOT EXISTS memory_source_review_observations (
        id INTEGER PRIMARY KEY,
        event_id TEXT NOT NULL REFERENCES memory_raw_events(id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        payload TEXT NOT NULL,
        UNIQUE(event_id, payload)
    )''')


def record(db, event, observation, created_at):
    if restricted():
        raise ProtectedContextError()
    lane, draft, bases, reasons = observation
    if (lane not in _REVIEW_LANES or not reasons or set(reasons) - _REASON_CODES
            or not any(basis.get('event_id') == event.id for basis in bases)):
        raise ValueError('source review observation is not bound to its primary source')
    payload = {'status': 'unverified', 'review': 'disagreed', 'lane': lane,
               'reasons': list(dict.fromkeys(reasons)), 'draft': draft, 'bases': bases}
    db.execute('INSERT INTO memory_source_review_observations(event_id,created_at,payload) '
               'VALUES (?,?,?) ON CONFLICT(event_id,payload) DO NOTHING',
               (event.id, created_at, json.dumps(payload, ensure_ascii=False, sort_keys=True)))
    return payload


def read(db, event_id):
    rows = db.execute('SELECT id,created_at,payload FROM memory_source_review_observations '
                      'WHERE event_id=? ORDER BY id', (event_id,)).fetchall()
    return [{'id': row['id'], 'created_at': row['created_at'], **json.loads(row['payload'])}
            for row in rows]
