"""Privacy-preserving native batch attempt audit, independent of semantic traces."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
import sqlite3

_ACTIVE = ContextVar('capture_batch_attempt', default=None)
_STAGES = ('admission', 'dispatch', 'prepare', 'save', 'finalize', 'recovery')
_OUTCOMES = ('started', 'published', 'rejected', 'rolled_back', 'requeued', 'blocked', 'unknown')
_CATEGORIES = ('target_version', 'support_version', 'version_conflict', 'publication_conflict',
               'admission_invalid', 'model_unconfirmed', 'provider_unavailable', 'lease_lost',
               'input_rejected', 'storage_constraint', 'storage_unconfirmed', 'processing_cancelled',
               'internal_error', 'receipt_fence_invalid', 'retry_exhausted', 'dispatch_interrupted',
               'completion_fence_interrupted')


@dataclass
class Attempt:
    batch_id: str
    number: int
    stage: str = 'dispatch'
    save_fault: tuple | None = None


@contextmanager
def bind_attempt(batch_id, number):
    attempt = Attempt(batch_id,number)
    token = _ACTIVE.set(attempt)
    try:
        yield attempt
    finally:
        _ACTIVE.reset(token)


def current_batch_attempt():
    """Return a join key only; model role traces retain their own privacy policy."""
    attempt = _ACTIVE.get()
    return None if attempt is None else (attempt.batch_id,attempt.number)


def mark_stage(stage):
    attempt = _ACTIVE.get()
    if attempt is not None and stage in ('prepare','save'):
        attempt.stage = stage


def _version(value):
    return value if type(value) is int and 0 < value <= 2**63-1 else None


def classify(error):
    from .model import ModelError, ModelProviderUnavailable, ProcessingCancelled
    from .queue import LeaseLost
    from .thought_store import ThoughtConflict, ThoughtVersionConflict
    if isinstance(error,ThoughtVersionConflict):
        category=error.kind if error.kind in ('target_version','support_version') else 'version_conflict'
        return category,_version(error.expected),_version(error.observed)
    for typ,category in ((ThoughtConflict,'publication_conflict'), (LeaseLost,'lease_lost'),
            (ModelProviderUnavailable,'provider_unavailable'),(ProcessingCancelled,'processing_cancelled'),
            (ModelError,'model_unconfirmed'),(sqlite3.IntegrityError,'storage_constraint'),
            (sqlite3.Error,'storage_unconfirmed'),(ValueError,'input_rejected')):
        if isinstance(error,typ):
            return category,None,None
    return 'internal_error',None,None


def note_save_fault(error):
    attempt = _ACTIVE.get()
    if attempt is not None and attempt.stage == 'save' and attempt.save_fault is None:
        attempt.save_fault=classify(error)



def note_published(db):
    attempt = _ACTIVE.get()
    if attempt is not None:
        record(db,attempt.batch_id,attempt.number,'save','published')


def published(db,batch_id,attempt):
    return db.execute("SELECT 1 FROM memory_capture_batch_attempt_events "
                      "WHERE batch_id=? AND attempt=? AND stage='save' AND outcome='published' LIMIT 1",
                      (batch_id,attempt)).fetchone() is not None


def schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS memory_capture_batch_attempt_events ("
               "id INTEGER PRIMARY KEY,batch_id TEXT NOT NULL REFERENCES memory_capture_batches(batch_id) "
               "ON DELETE CASCADE,attempt INTEGER NOT NULL,stage TEXT NOT NULL,outcome TEXT NOT NULL,"
               "category TEXT,expected_version INTEGER,observed_version INTEGER,recorded_at TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS memory_capture_batch_attempt_join "
               "ON memory_capture_batch_attempt_events(batch_id,attempt,id)")


def record(db,batch_id,attempt,stage,outcome,*,fault=None):
    """Append fixed non-secret labels; caller must own a scheduler write."""
    if not db.in_transaction or stage not in _STAGES or outcome not in _OUTCOMES or attempt not in (1,2):
        raise ValueError('invalid batch audit event')
    category,expected,observed = fault or (None,None,None)
    if category is not None and category not in _CATEGORIES:
        raise ValueError('invalid batch audit category')
    db.execute("INSERT INTO memory_capture_batch_attempt_events "
               "(batch_id,attempt,stage,outcome,category,expected_version,observed_version,recorded_at) "
               "VALUES (?,?,?,?,?,?,?,?)",
               (batch_id,attempt,stage,outcome,category,_version(expected),_version(observed),
                datetime.now(timezone.utc).isoformat()))
