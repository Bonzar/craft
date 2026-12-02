"""The shared frozen research cycle, limited to the grounds of a known dependent."""
from .capture_question_research import PreparedProcessing, QuestionResearch
from .frozen_single_source import FrozenSingleSource
from .model import ModelError
from .thought_answering import can_refresh, whole_refresh_scope
from .thought_engine import ThoughtEngine
from .thought_publication import _fresh_material
from .thought_selection import ThoughtSelection
from .thought_store import same_meaning_version


class RefreshResearch(QuestionResearch):
    def __init__(self, engine, previous, packet):
        super().__init__(engine, previous.question or engine.question_texts(previous)[0])
        self.refresh = {'text': previous.text, 'questions': engine.question_texts(previous)}
        self.initial_context = self.offer(packet)
        for _, basis in packet:
            if 'thought_id' in basis:
                thought = self.selection.get(basis['thought_id'], basis['version'])
                if thought is not None:
                    self.opened[thought.id] = thought
        self.opened[previous.id] = previous
        self.event_ids.update(b['event_id'] for _, b in packet if 'event_id' in b)
        self.thought_ids.update(b['thought_id'] for _, b in packet if 'thought_id' in b)

    def read(self, args):
        # The causal grounds are presented up front; no whole-graph lookup
        # or unrestricted navigation is necessary for an existing dependency.
        return None


def refresh_in_common_processing(engine, previous, cycle_factory, *, additional=()):
    if not can_refresh(engine, previous):
        return previous
    pending, roots, seen = list(previous.bases), [], set()
    while pending:
        basis = pending.pop()
        if basis.get('thought_id') != previous.id:
            roots.append(basis)
            continue
        version = basis['version']
        if version not in seen:
            seen.add(version)
            historical = engine.thoughts.get(previous.id, version)
            if historical is None:
                raise ModelError('refresh lost its prior basis version')
            pending.extend(historical.bases)
    roots.extend(engine._basis(row) for row in additional if row.id != previous.id)
    scope = whole_refresh_scope(engine, previous)
    _, records, bases = _fresh_material(engine, [({'text': previous.text, 'question': None}, roots)],
                                      previous.origin, whole_refresh=scope)
    packet = list(zip(records[1:], bases[1:]))
    prior_versions = {}
    canonical = getattr(engine.thoughts, 'resolve_alias', lambda key:key)
    for basis in roots:
        if 'thought_id' not in basis or basis['thought_id'] == previous.id:
            continue
        key = canonical(basis['thought_id'])
        old = engine.thoughts.get(basis['thought_id'], basis['version'])
        if old is not None and (key not in prior_versions or old.version > prior_versions[key].version):
            prior_versions[key] = old

    changed = {}
    for key, old in prior_versions.items():
        head = engine.thoughts.get(key)
        if head is not None and (head.id != old.id or
                                  (head.version != old.version and not same_meaning_version(old, head))):
            changed[key] = head.version
    # Ensure causal updates remain directly exposed even when ordinary search
    # expands a not-yet-fresh node to other underlying material. A not-yet-fresh
    # revision is not itself safe to offer as support.
    present = {basis['thought_id']:basis['version'] for _, basis in packet if 'thought_id' in basis}
    if any(present.get(key) != version for key,version in changed.items()):
        raise ModelError('current changed dependency is not ready for refresh')
    packet = [(dict(record, refresh_causal_update=True) if basis.get('thought_id') in changed else record, basis)
              for record,basis in packet]
    admitted = {b['thought_id'] for _, b in packet if 'thought_id' in b}
    selection = ThoughtSelection(engine.thoughts, thought_ids=tuple(admitted | {previous.id}),
                                 agent_bound=True, current_only=True,
                                 lexical_retrieval=engine.retrieval)
    selected = ThoughtEngine(selection, engine.model, engine.candidates, retrieval=engine.retrieval)
    selected._emit = engine._emit
    if selection.get(previous.id) != previous:
        raise ModelError('refresh target changed before research')
    research = RefreshResearch(selected, previous, packet)
    adapter = FrozenSingleSource(selected, cycle_factory)
    with cycle_factory() as cycle:
        try:
            body, envelope = cycle.research(research)
        finally:
            research.seal()
        if not isinstance(body, dict):
            raise ModelError('invalid refresh decision')
        body = dict(body)
        research.submit_duplicate_candidates(body.pop('duplicate_candidates', ()))
        if not body.get('thoughts'):
            body = cycle.complete_from_frozen(envelope, research.question)
        if body == {'thoughts': [], 'needs_detail': None}:
            if changed:
                raise ModelError('refresh cannot leave the old state after a semantic dependency update')
            return previous
        draft = {key: body.get(key) for key in ('thoughts', 'needs_detail')}
        required_basis = {(key, version) for key, version in changed.items()}
        verified = adapter.review(cycle, envelope, research.catalog(), draft,
                                  question=research.question, required_basis=required_basis)
        if len(verified) != 1:
            raise ModelError('refresh review requires a single supported result')
        current, reviewed_bases = verified[0]
        target = {'id': previous.id, 'version': previous.version,
                  'text': previous.text, 'question': previous.question}
        if cycle.verify_target(envelope, research.question, target, current) != 'same':
            raise ModelError('refresh candidate does not confirm the target identity')
        unchanged = (current['text'] == previous.text or cycle.verify_target(
            envelope, research.question, target, current, reuse=True) == 'same')
        verified = ((dict(current, meaning_changed=not unchanged),
                     [selected._basis(previous), *reviewed_bases]),)
    return PreparedProcessing(research, previous.origin, verified=verified, target=previous,
                              whole_refresh=scope).commit()

