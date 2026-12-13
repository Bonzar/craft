"""Unsigned QA contract for matching one future TEST scoped UPDATE attempt."""
from dataclasses import asdict, dataclass
from enum import StrEnum
import json
import re


def require_hash(value):
    if not isinstance(value,str) or not re.fullmatch('[0-9a-f]{64}',value):
        raise ValueError('expected lowercase SHA-256')


def require_time(value):
    if type(value) is not int or value <= 0:
        raise ValueError('expected positive UTC epoch second')


@dataclass(frozen=True)
class Launch:
    stage: str
    mode: str
    release: str
    generation: str
    config_sha256: str
    mount_sha256: str
    session: str
    scope: str

    def __post_init__(self):
        for value in (self.generation,self.config_sha256,self.mount_sha256):
            require_hash(value)
        if not all(isinstance(value,str) and 0<len(value)<=200 and value.isprintable()
                   for value in (self.session,self.scope,self.mode,self.stage,self.release)):
            raise ValueError('invalid launch identity')


@dataclass(frozen=True)
class Correction:
    batch_id: str
    event_id: str
    stream: str
    epoch: str
    delivery_seq: int
    receipt_sha256: str

    def __post_init__(self):
        require_hash(self.batch_id)
        require_hash(self.receipt_sha256)
        if (not re.fullmatch('event-[0-9a-f]{64}',self.event_id)
                or type(self.delivery_seq) is not int or self.delivery_seq<1
                or not all(isinstance(value,str) and 0<len(value)<=200 and value.isprintable()
                           for value in (self.stream,self.epoch))):
            raise ValueError('invalid correction receipt identity')


@dataclass(frozen=True)
class Head:
    thought_id: str
    version: int
    content_sha256: str

    def __post_init__(self):
        require_hash(self.content_sha256)
        if (not re.fullmatch('thought-[0-9a-f]{32}',self.thought_id)
                or type(self.version) is not int or self.version<1):
            raise ValueError('invalid prior head identity')


@dataclass(frozen=True)
class Lease:
    event_id: str
    token: str
    expires_at: int

    def __post_init__(self):
        require_time(self.expires_at)
        if (not re.fullmatch('event-[0-9a-f]{64}',self.event_id)
                or not re.fullmatch('[0-9a-f]{32}',self.token)):
            raise ValueError('invalid lease identity')


@dataclass(frozen=True)
class Attempt:
    launch: Launch
    correction: Correction
    prior_head: Head
    lease: Lease
    reviewed_material_sha256: str

    def __post_init__(self):
        require_hash(self.reviewed_material_sha256)
        if self.lease.event_id!=self.correction.event_id:
            raise ValueError('lease must own the correction event')


@dataclass(frozen=True)
class ProposedPermit:
    attempt: Attempt
    issued_at: int
    expires_at: int
    purpose: str = 'isolated-postgresql-scoped-update-v1'

    def __post_init__(self):
        require_time(self.issued_at)
        require_time(self.expires_at)
        if not self.issued_at<self.expires_at<=self.attempt.lease.expires_at:
            raise ValueError('permit must expire by its lease bound')

    def unsigned_bytes(self):
        return (json.dumps(asdict(self),sort_keys=True,separators=(',',':'))+'\n').encode()


@dataclass(frozen=True)
class Completion:
    attempt: Attempt
    resulting_head: Head

    def __post_init__(self):
        prior=self.attempt.prior_head
        if (self.resulting_head.thought_id!=prior.thought_id
                or self.resulting_head.version!=prior.version+1):
            raise ValueError('completion must reference the next version of the reviewed head')


class Match(StrEnum):
    MATCHED_FIXTURE = 'matched_fixture'
    DENY_PROFILE = 'deny_profile'
    DENY_RECEIPT = 'deny_receipt'
    DENY_MATERIAL = 'deny_material'
    REACQUIRE_LEASE = 'reacquire_lease'
    REFREEZE_HEAD = 'refreeze_head'
    DENY_TARGET = 'deny_target'
    DENY_PERMIT_TIME = 'deny_permit_time'
    ALREADY_RECORDED = 'already_recorded'
    DENY_COMPLETION_CONFLICT = 'deny_completion_conflict'


def match_fixture(permit, observed, *, now, completed=None):
    """Compare synthetic inputs only. Performs no signature validation or writes.

    The completion input must be the durable record keyed by the exact correction
    receipt. A future runtime must fetch it and all observations inside its fenced
    transaction and obtain the clock and authority from that boundary.
    """
    attempt=permit.attempt
    if (permit.purpose!='isolated-postgresql-scoped-update-v1'
            or (observed.launch.stage,observed.launch.mode)!=('test','scoped_update')
            or attempt.launch!=observed.launch):
        return Match.DENY_PROFILE
    if attempt.correction!=observed.correction:
        return Match.DENY_RECEIPT
    if type(now) is not int or now<permit.issued_at:
        return Match.DENY_PERMIT_TIME
    if completed is not None:
        if now>=permit.expires_at:
            return Match.DENY_PERMIT_TIME
        return Match.ALREADY_RECORDED if completed.attempt==attempt else Match.DENY_COMPLETION_CONFLICT
    if attempt.lease!=observed.lease or now>=observed.lease.expires_at:
        return Match.REACQUIRE_LEASE
    if now>=permit.expires_at:
        return Match.DENY_PERMIT_TIME
    if attempt.prior_head!=observed.prior_head:
        if (attempt.prior_head.thought_id!=observed.prior_head.thought_id
                or observed.prior_head.version<=attempt.prior_head.version):
            return Match.DENY_TARGET
        return Match.REFREEZE_HEAD
    if attempt.reviewed_material_sha256!=observed.reviewed_material_sha256:
        return Match.DENY_MATERIAL
    return Match.MATCHED_FIXTURE
