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


def source_card_scope(thoughts, db, *, thought_id, expected_version):
    """Resolve only a current source thought with an unambiguous pinned raw basis.

    A persisted scope label is not owner authority. Combine the result with
    independently provisioned entitlement in the same write transaction.
    """
    from .thought_store import ThoughtConflict

    if not db.in_transaction:
        raise ProofRejected()
    card = thoughts.get(thought_id)
    if (card is None or card.id != thought_id or card.version != expected_version
            or card.origin.get('kind') != 'source_interpretation'
            or card.metadata.get('selection_context') is not None or not card.bases):
        raise ProofRejected()
    scope = card.origin.get('scope')
    if not _scope(scope) or scope.casefold() in {'default', 'own', 'global', 'public', 'unknown', 'generic'}:
        raise ProofRejected()
    origin = card.origin.get('event_id')
    if not any(b.get('event_id') == origin for b in card.bases):
        raise ProofRejected()
    try:
        for basis in card.bases:
            if ('thought_id' in basis or type(basis.get('event_id')) is not str
                    or type(basis.get('span')) is not dict
                    or not _OWNER.fullmatch(basis.get('content_hash', ''))):
                raise ProofRejected()
            checked = thoughts._pin_basis(db, basis)
            row = db.execute('SELECT scope FROM memory_raw_events WHERE id=?',
                             (checked['event_id'],)).fetchone()
            if row is None or row[0] != scope:
                raise ProofRejected()
    except (ValueError, TypeError, ThoughtConflict):
        raise ProofRejected() from None
    return scope
