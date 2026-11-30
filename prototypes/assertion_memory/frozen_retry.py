"""Bound a frozen source to two dispatches without dropping its first receipt."""
import json
import re

from .model import ModelError

_FENCE = 'Frozen source already dispatched; explicit recovery required'
_MAX_DISPATCHES = 2


def frozen_checkpoint(db, job_id):
    row = db.execute('SELECT progress FROM memory_source_draft_checkpoints WHERE job_id=?',
                     (job_id,)).fetchone()
    state = json.loads(row[0]) if row else None
    return state if isinstance(state, dict) and 'frozen_dispatch' in state else None


def _job_eligible(db, job_id):
    row = db.execute('SELECT phase,status,extracted_ids FROM memory_capture_jobs WHERE id=?',
                     (job_id,)).fetchone()
    return bool(row and row[0]=='extract' and row[1]=='running' and json.loads(row[2])==[])


def _save(db, job_id, state):
    db.execute('UPDATE memory_source_draft_checkpoints SET progress=? WHERE job_id=?',
               (json.dumps(state), job_id))


def arm_frozen_dispatch(db, job_id, phase, digest):
    """Caller already owns a current claim and its write transaction."""
    if phase!='extract' or not _job_eligible(db, job_id) or not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ModelError(_FENCE)
    state = frozen_checkpoint(db, job_id)
    if state is None:
        seen = db.execute('SELECT progress FROM memory_source_draft_checkpoints WHERE job_id=?',
                          (job_id,)).fetchone()
        if seen is not None:
            raise ModelError(_FENCE)
        progress = dict(frozen_dispatch=digest, accepted=[], feedback=[], context_ids=[],
                        dispatch_history=[{'outcome':'armed'}])
        if db.execute('INSERT OR IGNORE INTO memory_source_draft_checkpoints(job_id,progress) '
                      'VALUES(?,?)', (job_id, json.dumps(progress))).rowcount!=1:
            raise ModelError(_FENCE)
        return
    history = state.get('dispatch_history')
    if (state['frozen_dispatch']!=digest or not isinstance(history,list)
            or len(history)!=1 or history[0].get('outcome')!='matched_failed'
            or any(state.get(key)!=[] for key in ('accepted','feedback','context_ids'))):
        raise ModelError(_FENCE)
    history.append({'outcome':'armed'})
    _save(db, job_id, state)


def classify_frozen_failure(db, job_id, error):
    """Return (may_retry, original_safe_cause) inside the queue failure transaction."""
    state = frozen_checkpoint(db, job_id)
    if state is None:
        return None
    history = state.get('dispatch_history')
    first = ('MatchedProviderTurnFailed: provider turn failed'
             if history and history[0].get('outcome')=='matched_failed' else None)
    # FrozenSingleSource.resume deliberately has no implementation. A partial
    # publication is terminal here; do not schedule it even once.
    phase = db.execute('SELECT phase FROM memory_capture_jobs WHERE id=?', (job_id,)).fetchone()
    if phase and phase[0]=='partial_source':
        return False, first or 'Frozen source checkpoint requires explicit recovery'
    if not history or history[-1].get('outcome')!='armed' or not _job_eligible(db, job_id):
        return False, first
    from .turn_source.capture_repair import MatchedProviderTurnFailed
    if type(error) is MatchedProviderTurnFailed:
        history[-1]['outcome']='matched_failed'
        # Do not persist provider text or upstream identifiers.
        history[-1]['cause']='provider_turn_failed'
        _save(db, job_id, state)
        # A processing exception after a confirmed retry may be different; the
        # first matched failure remains durable and remains the queue cause.
        return len(history)<_MAX_DISPATCHES, first or 'MatchedProviderTurnFailed: provider turn failed'
    history[-1]['outcome']='unconfirmed'
    _save(db, job_id, state)
    return False, first


def preserve_frozen_partial(db, job_id, progress):
    """Merge the draft's ordinary durable continuation with the existing fence."""
    state = frozen_checkpoint(db, job_id)
    if state is None:
        return progress
    history = state.get('dispatch_history')
    if history and history[-1].get('outcome')=='armed':
        history[-1]['outcome']='partial'
    return state | progress


def close_frozen_dispatch(db, job_id):
    """Record completion in the same transaction as the existing completion update."""
    state = frozen_checkpoint(db, job_id)
    history = state.get('dispatch_history') if state else None
    if history and history[-1].get('outcome') in ('armed','partial'):
        history[-1]['outcome']='completed'
        _save(db, job_id, state)
    return state is not None
