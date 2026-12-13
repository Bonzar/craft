"""Opt-in component contract; not registered in any current ingress."""
from dataclasses import dataclass
import hmac
import re

from .queue_pause_proof import ProofRejected, ProvenOwner

_OWNER = re.compile(r'[0-9a-f]{64}\Z')


def _scope(value):
    # Opaque canonical Base ID; do not trim, alias or case-fold it.
    return (type(value) is str and 0 < len(value) <= 256
            and value != '*' and not any(ch.isspace() or not ch.isprintable() for ch in value))


@dataclass(frozen=True)
class CorrectionEntitlement:
    owner_sha256: str
    lane: str
    canonical_scope: str


def parse_correction_entitlement(trusted_policy, *, bound_lane, bound_owner):
    """Parse optional member of already authenticated operator policy.

    Caller must first establish file trust and verify the enclosing owner policy.
    This function is deliberately not called by deployed endpoints.
    """
    if (type(trusted_policy) is not dict or bound_lane not in ('test', 'prod')
            or type(bound_owner) is not str or not _OWNER.fullmatch(bound_owner)):
        raise ProofRejected()
    if 'owner_correction_entitlement' not in trusted_policy:
        return None
    value = trusted_policy['owner_correction_entitlement']
    if (type(value) is not dict or set(value) != {'owner_sha256', 'lane', 'canonical_scope'}
            or value['lane'] != bound_lane or type(value['owner_sha256']) is not str
            or not _OWNER.fullmatch(value['owner_sha256'])
            or not hmac.compare_digest(value['owner_sha256'], bound_owner)
            or not _scope(value['canonical_scope'])):
        raise ProofRejected()
    return CorrectionEntitlement(bound_owner, bound_lane, value['canonical_scope'])


def require_correction_scope(entitlement, *, proof, bound_lane, requested_scope, target_scope):
    """Compare trusted provisioning and target scope with already verified proof."""
    if (type(entitlement) is not CorrectionEntitlement
            or bound_lane not in ('test', 'prod')
            or type(proof) is not ProvenOwner or proof.lane != bound_lane
            or type(proof.owner) is not str or not _OWNER.fullmatch(proof.owner)
            or type(entitlement.owner_sha256) is not str
            or not _OWNER.fullmatch(entitlement.owner_sha256)
            or entitlement.lane != bound_lane
            or not hmac.compare_digest(entitlement.owner_sha256, proof.owner)
            or not all(map(_scope, (entitlement.canonical_scope, requested_scope, target_scope)))
            or entitlement.canonical_scope != requested_scope or requested_scope != target_scope):
        raise ProofRejected()
    return target_scope


@dataclass(frozen=True)
class SourceCardProvenance:
    scope: str
    sessions: frozenset[str]
    session_bases: frozenset[str]


def source_card_provenance(db, *, thought_id, expected_version):
    """Resolve current source-only scope from every exact immutable provenance leaf.

    An old origin may omit a scope label, but it must still name its own
    directly pinned raw event. The caller also checks the independent lane
    entitlement; no body-supplied scope participates in the resolution.
    """
    from .thought_processing_selection import canonical_session_id
    from .thought_payload import decode_payload
    from .thought_source_policy import event_eligibility
    from .thought_store import ThoughtConflict, _hash, _span

    if not db.in_transaction or type(expected_version) is not int or expected_version<1:
        raise ProofRejected()
    current=db.execute('SELECT current_version FROM memory_thoughts WHERE id=?',(thought_id,)).fetchone()
    if current is None or current[0]!=expected_version:
        raise ProofRejected()

    def valid_scope(value):
        return _scope(value) and value.casefold() not in {'default','own','global','public','unknown','generic'}

    def version(key):
        row=db.execute('SELECT payload,content_hash FROM memory_thought_versions '
                       'WHERE thought_id=? AND version=?',key).fetchone()
        if row is None:
            raise ProofRejected()
        value=decode_payload(row[0])
        if (value.get('id'),value.get('version'))!=key or _hash(value)!=row[1]:
            raise ProofRejected()
        return value

    def check_pin(basis,value,text):
        digest=basis.get('content_hash')
        if (type(digest) is not str or not _OWNER.fullmatch(digest)
                or _hash({'source':value,'span':basis.get('span'),
                          'text':_span(text,basis.get('span'))})!=digest):
            raise ProofRejected()

    root=(thought_id,expected_version)
    scopes=set()
    sessions=set()
    session_bases=set()
    active=set()
    done=set()
    try:
        pending=[(root,version(root),False)]
        while pending:
            key,value,leaving=pending.pop()
            if leaving:
                active.remove(key)
                done.add(key)
                continue
            if key in done:
                continue
            if key in active:
                raise ProofRejected()
            active.add(key)
            pending.append((key,value,True))
            origin,metadata,bases=(value[k] for k in ('origin','metadata','bases'))
            kind=origin.get('kind')
            if (kind not in ('source_interpretation','inference') or key==root and kind!='source_interpretation'
                    or metadata.get('selection_context') is not None or not bases
                    or metadata.get('synthetic') is True or origin.get('synthetic') is True
                    or metadata.get('verification')=='legacy_unverified'):
                raise ProofRejected()
            if 'scope' in origin:
                label=origin['scope']
                if not valid_scope(label):
                    raise ProofRejected()
                scopes.add(label)
            if kind=='source_interpretation':
                event_id=origin.get('event_id')
                if type(event_id) is not str or not event_id or not any(b.get('event_id')==event_id for b in bases):
                    raise ProofRejected()
            for basis in bases:
                if ('owner_correction' in basis or ('event_id' in basis)==('thought_id' in basis)):
                    raise ProofRejected()
                if 'event_id' in basis:
                    raw=db.execute('SELECT * FROM memory_raw_events WHERE id=?',(basis['event_id'],)).fetchone()
                    if raw is None:
                        raise ProofRejected()
                    raw=dict(raw)
                    raw_meta=decode_payload(raw['metadata'])
                    if (not event_eligibility(raw)['allowed'] or not valid_scope(raw['scope'])
                            or raw_meta.get('synthetic') is True):
                        raise ProofRejected()
                    check_pin(basis,raw,raw['prompt'])
                    scopes.add(raw['scope'])
                    session=canonical_session_id(raw)
                    if type(session) is not str or not session.strip():
                        raise ProofRejected()
                    sessions.add(session)
                    native=raw_meta.get('native_session_id')
                    session_bases.add('metadata.native_session_id' if isinstance(native,str) and native.strip()
                                      else 'stored_session_id_fallback')
                else:
                    child=(basis['thought_id'],basis.get('version'))
                    if type(child[0]) is not str or type(child[1]) is not int or child[1]<1:
                        raise ProofRejected()
                    anchored=version(child)
                    check_pin(basis,anchored,anchored['text'])
                    pending.append((child,anchored,False))
                if len(scopes)>1:
                    raise ProofRejected()
    except (ValueError,TypeError,KeyError,ThoughtConflict):
        raise ProofRejected() from None
    if len(scopes)!=1:
        raise ProofRejected()
    return SourceCardProvenance(next(iter(scopes)),frozenset(sessions),frozenset(session_bases))


def source_card_scope(thoughts,db,*,thought_id,expected_version):
    return source_card_provenance(db,thought_id=thought_id,expected_version=expected_version).scope
