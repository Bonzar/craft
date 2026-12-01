"""Transactional projection of a reviewed exact duplicate pair."""
from datetime import datetime, timezone
import json

from .processing_provenance import attach_repeat_source, repeat_sources
from .thought_selection import ThoughtSelection
from .thought_store import ThoughtConflict, _check_publication


def same_admission(arch, left, right):
    if any('selection_context' in thought.metadata or thought.metadata.get('verification') != 'accepted'
           for thought in (left, right)):
        return False
    selection = ThoughtSelection(arch, session_id='pair-admission-validation')
    with arch.store.transaction() as db:
        a = selection._derived_attributes(left, db)
        b = selection._derived_attributes(right, db)
    return bool(a[0]) and a == b


def merge_confirmed_pair(arch, left, right):
    if left.id == right.id:
        raise ValueError('Merge requires two distinct canonical cards')
    with arch.store.transaction(write=True) as db:
        _check_publication(db)
        if any(arch.get(t.id) != t for t in (left, right)):
            raise ThoughtConflict('duplicate review head changed')
        if not same_admission(arch, left, right):
            raise ValueError('Duplicate cards do not share the same source admission boundary')
        keep, retire = sorted((left,right), key=lambda t:(t.created_at,t.id))
        ids = {keep.id, retire.id}
        # Copy complete supporting material, not the losing statement as a new claim.
        # Historical versions and their real spans remain untouched.
        pending = [*keep.bases,*retire.bases]
        keys, bases = set(), []
        while pending:
            basis = pending.pop(0)
            key = json.dumps(basis,sort_keys=True,ensure_ascii=False)
            if key in keys:
                continue
            keys.add(key)
            if basis.get('thought_id') in ids:
                prior = arch.get(basis['thought_id'],basis['version'])
                if prior is None:
                    raise ThoughtConflict('missing historical merge basis')
                pending.extend(prior.bases)
                continue
            if 'thought_id' in basis:
                head = arch.get(basis['thought_id'])
                if head is None:
                    raise ThoughtConflict('merge basis unavailable')
                basis = dict(basis,observed_head_version=head.version)
            bases.append(basis)
        repeated = (*repeat_sources(arch,keep.id,keep.version),
                    *repeat_sources(arch,retire.id,retire.version))
        # Snapshot visible head links before advancing either head.
        candidates = {edge['id']:edge for card in (keep,retire) for edge in arch.links(card.id)}
        active = []
        for edge in candidates.values():
            a,b = arch.get(edge['source_id']),arch.get(edge['target_id'])
            if ((a and a.version == edge['source_version']) and (b and b.version == edge['target_version'])):
                active.append(edge)
        merged = arch.publish(keep.text, keep.question or retire.question, keep.origin, bases,
                              dict(keep.metadata, meaning_version=keep.metadata.get('meaning_version',keep.version)),
                              thought_id=keep.id, expected_version=keep.version)
        for basis in repeated:
            attach_repeat_source(arch,merged,basis)
        for edge in active:
            source, target = edge['source_id'], edge['target_id']
            if source in ids and target in ids:
                continue
            arch.connect(merged.id if source in ids else source,
                         merged.id if target in ids else target,edge['meaning'],
                         source_version=merged.version if source in ids else edge['source_version'],
                         target_version=merged.version if target in ids else edge['target_version'],
                         source_span=None if source==retire.id else edge.get('source_span'),
                         target_span=None if target==retire.id else edge.get('target_span'),
                         metadata=edge['metadata'])
        arch.retire(retire.id,'Verified duplicate; former versions retained.',
                    {'verification':'accepted','kind':'duplicate_merge',
                     'expected_versions':{retire.id:retire.version}})
        db.execute('INSERT INTO memory_thought_aliases VALUES(?,?,?,?)',
                   (retire.id, merged.id, retire.version, merged.version))
        return merged
