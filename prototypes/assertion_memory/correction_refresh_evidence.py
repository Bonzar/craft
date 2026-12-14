"""Read-only current correction material; not yet a publishable thought basis."""
from hashlib import sha256
import json
import re

from .correction_entitlement import source_card_scope
from .queue_pause_proof import ProofRejected
from .thought_corrections import select
from .thought_store import ThoughtConflict, _span

_HEX = re.compile(r'[a-f0-9]{64}\Z')
_KIND = 'owner_correction_text_v1'


def _read(thoughts, db, thought_id, version, *, lane, scope):
    """All callers must be in a shared, lane-admitted read snapshot."""
    if lane not in ('test','prod') or source_card_scope(
            thoughts,db,thought_id=thought_id,expected_version=version)!=scope:
        raise ProofRejected()
    correction=select(db,thought_id,version)
    if not correction or type(correction['material'].get('text')) is not str:
        raise ThoughtConflict('No current signed text correction')
    evidence=correction['field_evidence'].get('text')
    if (type(evidence) is not dict or evidence.get('kind')!='signed_owner_correction'
            or evidence.get('owner')!=correction['verified_owner']
            or evidence.get('thought_id')!=thought_id or evidence.get('thought_version')!=version
            or evidence.get('lane')!=lane or evidence.get('scope')!=scope
            or type(evidence.get('body_sha256')) is not str or not _HEX.fullmatch(evidence['body_sha256'])):
        raise ProofRejected()
    text=correction['material']['text']
    revision=correction['correction_revision']
    digest=sha256(json.dumps([_KIND,thought_id,version,revision,lane,scope,
        evidence,text],sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    return (_KIND,thought_id,version,revision,digest,lane,scope),text,evidence


def current_text_correction_cause(thoughts, db, thought_id, version, *, lane, scope):
    """Canonical idempotency key; obtaining it doesn't create or claim work."""
    return _read(thoughts,db,thought_id,version,lane=lane,scope=scope)[0]


def materialize_text_correction(thoughts, db, cause, span, *, lane, scope):
    """Return an exact owner-authored span, separate from raw and model review."""
    if type(cause) not in (tuple,list) or len(cause)!=7 or cause[0]!=_KIND:
        raise ValueError('Invalid correction refresh cause')
    _,thought_id,version,_,_,bound_lane,bound_scope=cause
    if bound_lane!=lane or bound_scope!=scope:
        raise ProofRejected()
    current,text,evidence=_read(thoughts,db,thought_id,version,lane=lane,scope=scope)
    if tuple(cause)!=current:
        raise ThoughtConflict('Correction refresh cause is stale or does not match signed material')
    if type(span) is not dict or set(span)!={'start','end'}:
        raise ValueError('Explicit correction span required')
    return {'role':'owner_correction','text':_span(text,span),
            'verification':'owner_attestation','cause':current,
            'span':dict(span),'owner_basis':evidence}


def catalog_material(packet):
    """Flatten a verified read into the existing fragment catalog's typed pair."""
    cause=packet['cause']
    _,card,version,revision,digest,lane,scope=cause
    return ({'role':'owner_correction','text':packet['text'],
             'verification':'owner_attestation',
             'origin':{'kind':'signed_owner_correction','thought_id':card,
                       'thought_version':version,'correction_revision':revision}},
            {'owner_correction':dict(thought_id=card,version=version,correction_revision=revision,
                                    digest=digest,lane=lane,scope=scope),
             'span':dict(packet['span'])})


def catalog_reader(thoughts, db, *, lane, scope):
    """Bind the catalog resolver to this admitted read snapshot, not client scope."""
    def read(basis):
        address=basis.get('owner_correction')
        keys=('thought_id','version','correction_revision','digest','lane','scope')
        if (type(address) is not dict or set(address)!=set(keys)
                or set(basis)-{'owner_correction','span','meaning'}):
            raise ValueError('Invalid owner correction evidence address')
        cause=(_KIND,*(address[key] for key in keys))
        return catalog_material(materialize_text_correction(thoughts,db,cause,basis.get('span'),
                                                           lane=lane,scope=scope))
    return read
