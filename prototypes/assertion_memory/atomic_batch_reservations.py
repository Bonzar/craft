"""Experimental identity/timestamp reservations for a Base planning projection.

The exact same immutable Thought version must be produced in projection and
publication: basis fingerprints include created_at as well as ID and version.
Do not reuse a reservation outside its original accepted batch attempt.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

_ACTIVE = ContextVar('batch_publication_reservation', default=None)

@dataclass(frozen=True)
class Reservation:
    insert_id: str
    created_at: str

    @classmethod
    def new(cls):
        return cls('thought-' + uuid4().hex, datetime.now(timezone.utc).isoformat())

@contextmanager
def publication_slot(slot):
    """The ordinary ThoughtStore still owns version checks and actual write."""
    if not isinstance(slot, Reservation):
        raise TypeError('expected preallocated publication slot')
    if _ACTIVE.get() is not None:
        raise RuntimeError('nested publication slot is ambiguous')
    token = _ACTIVE.set(slot)
    try:
        yield
    finally:
        _ACTIVE.reset(token)

def identity_and_clock(thought_id):
    """A reserved insert always requires absence; a refinement keeps its ID."""
    slot = _ACTIVE.get()
    if slot is None:
        return None
    if thought_id is None:
        return slot.insert_id, slot.created_at, 0
    return thought_id, slot.created_at, None
