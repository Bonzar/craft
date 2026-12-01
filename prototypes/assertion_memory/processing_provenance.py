"""Persist only reviewed provenance, separately from semantic inference.

A repeat attaches a source to the exact existing version without changing its
payload or dependency index. A graph edge projects an existing, pinned basis
or records the identity of the thought that caused an automatic question.
"""

import json

from .thought_source_policy import thought_eligibility
from .thought_store import ThoughtConflict, _check_publication

_REPEAT_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_thought_repeat_sources (
    thought_id TEXT NOT NULL,
    thought_version INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    span_start INTEGER NOT NULL,
    span_end INTEGER NOT NULL,
    basis TEXT NOT NULL,
    PRIMARY KEY (thought_id, thought_version, event_id, span_start, span_end),
    FOREIGN KEY (thought_id, thought_version)
        REFERENCES memory_thought_versions (thought_id, version) ON DELETE CASCADE,
    FOREIGN KEY (event_id)
        REFERENCES memory_raw_events (id) ON DELETE CASCADE
)
"""


def attach_repeat_source(thought_store, thought, raw_basis):
    """Attach an already admitted, independently verified raw span.

    The caller owns the semantic decision that this source repeats the thought.
    This method revalidates the selected head and source bytes under the writer.
    Returns true only on the first insertion of that exact span.
    """
    if not isinstance(raw_basis, dict) or not raw_basis.get('event_id') or raw_basis.get('span') is None:
        raise ValueError('repeat source requires an exact raw event span')
    with thought_store.store.transaction(write=True) as db:
        _check_publication(db)
        if thought_store.get(thought.id) != thought:
            raise ThoughtConflict('repeat target changed before source attachment')
        pinned = thought_store._pin_basis(db, raw_basis)
        span = pinned['span']
        db.execute(_REPEAT_SCHEMA)
        return db.execute(
            """INSERT INTO memory_thought_repeat_sources
            (thought_id, thought_version, event_id, span_start, span_end, basis)
            VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
            (thought.id, thought.version, pinned['event_id'], span['start'], span['end'],
             json.dumps(pinned, sort_keys=True, ensure_ascii=False)),
        ).rowcount == 1


def repeat_sources(thought_store, thought_id, version=None):
    """Read additional provenance, not publication bases or dependencies."""
    with thought_store.store.transaction() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_thought_repeat_sources'").fetchone():
            return ()
        thought = thought_store.get(thought_id, version)
        if thought is None or not thought_eligibility(thought_store, thought)['allowed']:
            return ()
        rows = db.execute(
            """SELECT basis FROM memory_thought_repeat_sources
            WHERE thought_id=? AND thought_version=? ORDER BY event_id, span_start, span_end""",
            (thought.id, thought.version),
        )
        return tuple(thought_store._pin_basis(db, json.loads(row[0])) for row in rows)


def publish_grounded_links(thought_store, thought, *, question_origin=None, previous=None):
    """Project accepted bases and an admitted, internally generated origin.

    `question_origin` is the explicit (id, version) from the trusted queue,
    not from model output or the public question API. It records causation,
    not evidence, even when the answer was reused unchanged.
    """
    with thought_store.store.transaction(write=True) as db:
        _check_publication(db)
        if thought_store.get(thought.id) != thought:
            raise ThoughtConflict('link source changed before graph publication')
        links = []
        for basis in thought.bases:
            target_id = basis.get('thought_id')
            if not target_id or target_id == thought.id:
                continue
            links.append(thought_store.connect(
                thought.id, target_id, 'Thought rests on this reviewed evidence.',
                source_version=thought.version, target_version=basis['version'],
                target_span=basis.get('span'), metadata={'kind': 'verified_thought_support'},
            ))
        origins = set()
        if question_origin is not None:
            origins.add(tuple(question_origin))
        if previous is not None and previous.id == thought.id and previous.version != thought.version:
            for edge in thought_store.links(thought.id, include_inactive=True):
                if (edge['source_id'] == previous.id and edge['source_version'] == previous.version
                        and edge['metadata'].get('kind') == 'generated_question_origin'):
                    # A version update doesn't change which thought generated
                    # the question. Carry its exact still-active origin.
                    origin = thought_store.get(edge['target_id'])
                    if origin is not None and origin.version == edge['target_version']:
                        origins.add((origin.id, origin.version))
        for origin_id, origin_version in sorted(origins):
            if type(origin_version) is not int or origin_version < 1:
                raise ValueError('question origin requires an exact thought version')
            if origin_id != thought.id:
                origin = thought_store.get(origin_id, origin_version)
                if origin is None:
                    raise ThoughtConflict('admitted question origin no longer exists')
                if not thought_eligibility(thought_store, origin)['allowed']:
                    raise ValueError('question origin is not eligible')
                links.append(thought_store.connect(
                    thought.id, origin.id, 'This thought resolves a question generated from that thought.',
                    source_version=thought.version, target_version=origin.version,
                    metadata={'kind': 'generated_question_origin'},
                ))
        return tuple({edge['id']: edge for edge in links}.values())
