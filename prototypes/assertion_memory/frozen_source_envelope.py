"""Trusted host boundary for frozen capture, independent of intake group size."""
from dataclasses import dataclass
import hashlib
import json


@dataclass(frozen=True)
class FrozenSourceEnvelope:
    payload: bytes
    digest: str

    @classmethod
    def bind(cls, scope, slots):
        slots=tuple(slots)
        if not isinstance(scope,str) or not scope or not slots:
            raise ValueError('frozen source requires an admitted scope and slots')
        keys=[key for key,_ in slots]
        if any(type(key) is not str or not key for key in keys) or len(set(keys))!=len(keys):
            raise ValueError('frozen source slots must have distinct exact identities')
        payload=json.dumps({'scope':scope,'slots':dict(slots)},sort_keys=True,
            ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
        return cls(payload,hashlib.sha256(payload).hexdigest())


@dataclass(frozen=True)
class FrozenObjection:
    slot: int
    option: int
    reason: str
    repair_hint: str | None = None
