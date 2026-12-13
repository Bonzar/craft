"""Read-only research for an admitted capture question, owned by its generator."""
import json
from dataclasses import dataclass
from threading import Lock

from . import query_timing as timing
from .frozen_application_cycle import frozen_capture_tool, frozen_validate_tool
from .frozen_single_source import FrozenSingleSource
from .frozen_source_envelope import FrozenSourceEnvelope
from .model import ModelError
from .thought_engine_contract import semantic_text, thought_drafts
from .thought_support import prepare_support


class QuestionResearch:
    def __init__(self, engine, question, *, assertion=None):
        self.engine, self.question = engine, question
        self.assertion = assertion
        self.selection = engine.thoughts
        self.records = [{'role': 'verified_assertion' if assertion else 'question', 'text': question}]
        self.bases = [{}]
        self.thought_ids, self.event_ids, self.opened = set(), set(), {}
        self.lock = Lock()
        self.remaining = 32
        self.validation_remaining = 8
        self.initial_context = []
        self.bound_heads = set()
        self.reuse_candidates = []
        self.successor_candidates = []
        self.support_candidates = []
        self.support_candidate_ids = set()
        self.question_parent_id = None

    def seed_context(self, session_id, source_event_id, limit):
        # A manual session claim is only a hint for choosing recent context;
        # it cannot admit rows outside the already frozen question snapshot.
        if source_event_id is not None:
            if not self.selection.capture_bound or not self.selection.permits_capture_event(source_event_id):
                raise PermissionError('Question source is outside the frozen capture session')
            packet = self.engine._raw_packet(source_event_id, context_limit=limit)
            if not packet:
                raise PermissionError('Question source is not admitted evidence')
        elif session_id is not None and limit:
            from .thought_processing_selection import source_predicate

            sql, args = source_predicate((session_id,), alias='e')
            with self.engine.store.transaction() as db:
                recent = db.execute(
                    'SELECT e.id,e.actor,e.source,e.metadata,e.scope,e.recorded_at FROM memory_raw_events e '
                    'WHERE (' + sql + ') ORDER BY e.rowid DESC LIMIT ?', [*args, max(16, limit * 4)]).fetchall()
            anchor = next((row['id'] for row in recent
                           if self.engine._raw_allowed(dict(row, metadata=json.loads(row['metadata'])))), None)
            packet = self.engine._raw_packet(anchor, context_limit=limit - 1) if anchor is not None else []
        else:
            packet = []
        picked, used = [], 0
        for i, (record, basis) in enumerate(packet):
            length = len(record['text'])
            if used + length > 12000 and (i or source_event_id is None):
                continue
            picked.append((dict(record, dialogue_context=('trigger' if i == 0 and source_event_id
                                                           else 'preceding')), basis))
            used += length
        self.event_ids.update(basis['event_id'] for _, basis in picked)
        self.initial_context = self.offer(picked) if picked else []

    def seed_support_candidates(self, source_event_id, source_thought):
        """Offer exact admitted versions before the generator sees raw-only context."""
        if not self.event_ids:
            return
        parent_id = source_thought[0] if source_thought else None
        same_event, nearby, earlier = [], set(), set()
        use_history = source_event_id is not None and getattr(self.selection, 'capture_bound', False)
        for row in self.selection.list_thoughts():
            if (row.id == parent_id or row.origin.get('kind') != 'source_interpretation'
                    or row.metadata.get('verification') != 'accepted'
                    or self.engine._is_parallel_alternative(row)):
                continue
            # Refinement keeps the original attribution, not necessarily its direct raw basis.
            grounding_events = {b['event_id'] for b in row.bases
                                if (key := b.get('event_id')) is not None
                                and (key in self.event_ids or use_history)
                                and self.selection.permits_capture_event(key)}
            if not grounding_events:
                continue
            if source_event_id in grounding_events:
                same_event.append(row.id)
            elif grounding_events & self.event_ids:
                nearby.add(row.id)
            else:
                earlier.add(row.id)
        if len(same_event) > 8:
            same_event = [row.id for row in self.selection.search_text(
                self.question, limit=8, eligible_ids=set(same_event))]
        from_nearby = self.selection.search_text(self.question, limit=6, eligible_ids=nearby) if nearby else ()
        # An explicit reference can point further back than the raw dialogue window.
        # Offer a small retrieval lane of exact prior cards, without adding raw dialogue
        # or changing what is admitted. The reviewer still decides whether they ground it.
        from_earlier = self.selection.search_text(self.question, limit=4, eligible_ids=earlier) if earlier else ()
        for key in [*same_event, *(row.id for row in from_nearby), *(row.id for row in from_earlier)]:
            self.thought_ids.add(key)
            self.support_candidate_ids.add(key)
            material = self.read({'action': 'thought', 'id': key})
            if material is not None:
                self.support_candidates.append(material)

    def seed_unbound_support(self):
        """Give a standalone question a bounded shortlist of already admitted source cards."""
        if self.initial_context:
            return
        eligible = {
            row.id for row in self.selection.list_thoughts()
            if row.origin.get('kind') == 'source_interpretation'
            and row.metadata.get('verification') == 'accepted'
            and not self.engine._is_parallel_alternative(row)
        }
        if not eligible:
            return
        for row in self.selection.search_text(self.question, limit=6, eligible_ids=eligible):
            self.thought_ids.add(row.id)
            self.support_candidate_ids.add(row.id)
            material = self.read({'action': 'thought', 'id': row.id})
            if material is not None:
                self.support_candidates.append(material)

    def raw_anchors(self, bases):
        """Resolve raw provenance of exact admitted thought pins without widening scope."""
        pending = list(bases)
        seen, events = set(), set()
        while pending:
            basis = pending.pop()
            event = basis.get('event_id')
            if event is not None:
                if self.selection.permits_capture_event(event):
                    events.add(event)
                continue
            key = (basis.get('thought_id'), basis.get('version'))
            if not isinstance(key[0], str) or type(key[1]) is not int or key in seen:
                continue
            seen.add(key)
            row = self.selection.get(*key)
            if row is not None and (row.id, row.version) == key:
                pending.extend(row.bases)
        return events

    def has_question_update_source(self, bases, source_event_id, target):
        """Accept grounding via an exact checked source thought, not just a raw citation."""
        if not source_event_id or not self.selection.permits_capture_event(source_event_id):
            return False
        for basis in bases:
            key = (basis.get('thought_id'), basis.get('version'))
            if not isinstance(key[0], str) or key[0] == target.id or type(key[1]) is not int:
                continue
            row = self.selection.get(*key)
            if (row is not None and (row.id, row.version) == key
                    and row.origin.get('kind') == 'source_interpretation'
                    and row.metadata.get('verification') == 'accepted'
                    and any(b.get('event_id') == source_event_id and b.get('span') and b.get('meaning')
                            for b in row.bases)):
                return True
        return False

    def matching_sibling_answer(self, question, draft, bases, source_event_id, *, excluded=()):
        """Use exact grounded equality, independent of a relevance shortlist."""
        if (not source_event_id or not self.selection.capture_bound
                or source_event_id not in self.raw_anchors(bases)):
            return None

        def stable(basis):
            # Publication computes the fragment hash and drops the observed-head guard.
            # Immutable identity/version, coordinates and exact meaning still have to match.
            return {k: v for k, v in basis.items()
                    if k not in ('observed_head_version', 'content_hash')}

        expected = [stable(basis) for basis in bases]
        for row in self.selection.list_thoughts():
            if (row.id == self.question_parent_id or row.id in excluded
                    or row.origin.get('kind') != 'inference'
                    or row.text != draft['text'] or question not in self.engine.question_texts(row)):
                continue
            present = [stable(basis) for basis in row.bases]
            if not all(basis in present for basis in expected):
                continue
            self.opened[row.id] = row
            try:
                return self.existing_answer(row.id)
            except ModelError:
                continue
        return None

    def seed_candidates(self, source_event_id, source_thought=None):
        self.question_parent_id = source_thought[0] if source_thought else None
        if not self.initial_context:
            return
        # Recent dialogue helps resolve a reference; it is not the history
        # boundary for a source-proven update in the same admitted session.
        context_ids = set(self.event_ids)
        for_reuse, for_update = set(), set()
        for row in self.selection.list_thoughts():
            if (not self.engine.question_texts(row)
                    or row.metadata.get('verification') != 'accepted'
                    or self.engine._is_parallel_alternative(row)):
                continue
            raw_ids = self.raw_anchors(row.bases)
            if raw_ids & context_ids:
                for_reuse.add(row.id)
            if (source_event_id is not None and raw_ids and source_event_id not in raw_ids
                    and row.origin.get('kind') == 'inference'):
                for_update.add(row.id)

        def add(rows, shortlisted, limit):
            seen = {candidate['thought_id'] for candidate in shortlisted}
            for row in rows:
                if len(shortlisted) >= limit:
                    break
                if row.id in seen:
                    continue
                self.opened[row.id] = row
                try:
                    self.existing_answer(row.id)
                except ModelError:
                    self.opened.pop(row.id)
                    continue
                self.thought_ids.add(row.id)
                material = self.read({'action': 'thought', 'id': row.id})
                shortlisted.append({**material, 'questions': self.engine.question_texts(row)})
                seen.add(row.id)

        if source_thought is not None:
            parent = self.selection.get(source_thought[0])
            if parent is not None and parent.version == source_thought[1]:
                # An extracted statement can already answer the question despite no question label.
                add((parent,), self.reuse_candidates, 1)
        if for_reuse:
            seeded = len(self.reuse_candidates)
            budget = 2 + seeded
            add(self.selection.search_text(self.question, limit=10, eligible_ids=for_reuse),
                self.reuse_candidates, budget)
            # A deictic query can share no words with its answer. Keep the fallback
            # within the already admitted dialogue and source-anchored candidates.
            if len(self.reuse_candidates) == seeded:
                context = '\n'.join(fragment['text'] for row in self.initial_context
                                    for fragment in row.get('fragments', ()))
                if context:
                    add(self.selection.search_text(context, limit=10, eligible_ids=for_reuse),
                        self.reuse_candidates, budget)
        if for_update:
            # A fresh question can share only a paraphrase with the earlier question.
            # Reserve a second retrieval lane for the trigger's exact source text.
            # Only already admitted prior answers compete, not source interpretations.
            add(self.selection.search_text(self.question, limit=12, eligible_ids=for_update),
                self.successor_candidates, 6)
            trigger = next((record['text'] for record, basis in zip(self.records, self.bases)
                            if basis.get('event_id') == source_event_id), None)
            if trigger:
                add(self.selection.search_text(trigger, limit=16, eligible_ids=for_update),
                    self.successor_candidates, 12)

    def seed_assertion_candidates(self):
        for row in self.selection.search_text(self.question, limit=12):
            if row.id in self.opened:
                continue
            self.thought_ids.add(row.id)
            material = self.read({'action': 'thought', 'id': row.id})
            try:
                self.existing_answer(row.id)
            except ModelError:
                continue
            self.reuse_candidates.append({**material, 'text': row.text,
                                          'questions': self.engine.question_texts(row)})

    def seal(self):
        with self.lock:
            self.selection.capture_reads_closed = True

    def catalog(self):
        return prepare_support(self.records, self.bases)

    def envelope(self):
        scopes = self.selection.context['scopes']
        return FrozenSourceEnvelope.bind(
            scopes[0] if scopes else 'all-admitted-question-scopes',
            [('capture-question', self.catalog().wire)])

    def dispatch(self, message):
        result = {'jsonrpc': '2.0', 'id': message.get('id')}
        with self.lock:
            closed = self.selection.capture_reads_closed
            if message.get('jsonrpc') == '2.0':
                if message.get('method') == 'tools/list':
                    return {**result, 'result': {'tools': [frozen_validate_tool()] + ([] if closed else [frozen_capture_tool()])}}
                params = message.get('params')
                if (self.validation_remaining and message.get('method')=='tools/call'
                        and type(params) is dict and params.get('name')=='frozen_validate'
                        and type(params.get('arguments')) is dict and set(params['arguments'])=={'proposal'}):
                    self.validation_remaining -= 1
                    feedback=self.validate_proposal(params['arguments']['proposal'])
                    return {**result,'result':{'content':[{'type':'text','text':json.dumps(feedback)}]}}
                if (not closed and self.remaining and message.get('method') == 'tools/call'
                        and isinstance(params, dict) and params.get('name') == 'frozen_capture'
                        and isinstance(params.get('arguments'), dict)):
                    self.remaining -= 1
                    data = self.read(params['arguments'])
                    if data is not None:
                        return {**result, 'result': {'content': [
                            {'type': 'text', 'text': json.dumps(data, ensure_ascii=False)}]}}
            return {**result, 'error': {'code': -32602, 'message': 'Tool not available'}}

    def validate_proposal(self, body):
        """No read amplification: only shape, local option count, and already-opened IDs."""
        fields = {'thoughts','needs_detail','reuse_id','target_id','resolved_question','duplicate_candidates'}
        if type(body) is not dict or set(body)-fields or body.get('needs_detail') is not None:
            return {'valid':False,'errors':['unexpected draft structure']}
        problems=[]
        for name in ('reuse_id','target_id'):
            key=body.get(name)
            if key is not None and (not isinstance(key,str) or key not in self.opened):
                problems.append(name+' does not reference a disclosed card')
        if body.get('reuse_id') is not None and body.get('target_id') is not None:
            problems.append('reuse_id and target_id are mutually exclusive')
        if body.get('thoughts') is not None:
            try:
                thought_drafts({'thoughts':body['thoughts'],'needs_detail':None},
                               support_count=len(self.catalog().fragments))
            except ModelError:
                problems.append('invalid draft shape or support options')
        elif body.get('reuse_id') is None and not self.assertion:
            problems.append('return a draft list or a reuse decision')
        return {'valid':not problems,'errors':problems}

    def read(self, args):
        action = args.get('action')
        if action == 'search' and set(args) in ({'action', 'query'}, {'action', 'query', 'event_date'}):
            query, day = args['query'], args.get('event_date')
            if 'event_date' in args:
                from .event_time import is_calendar_day
                if not is_calendar_day(day):
                    return None
            if isinstance(query, str) and query.strip() and len(query) <= 1000:
                return self.search(query) if day is None else self.search(query, event_date=day)
        if set(args) != {'action', 'id'} or not isinstance(args['id'], str):
            return None
        key = args['id']
        if action == 'source' and key in self.event_ids:
            packet = self.engine._raw_packet(key)
            return self.offer(packet) if packet else None
        if action not in ('thought', 'links') or key not in self.thought_ids:
            return None
        thought = self.selection.get(key)
        if thought is None:
            return None
        if action == 'links':
            edges = self.selection.links(key)[:20]
            self.thought_ids.update(endpoint for edge in edges
                                    for endpoint in (edge['source_id'], edge['target_id']))
            return {'links': edges}
        self.opened[key] = thought
        sources = [basis['event_id'] for basis in thought.bases
                   if 'event_id' in basis and self.selection.permits_capture_event(basis['event_id'])]
        self.event_ids.update(sources)
        return {'thought_id': key, 'version': thought.version, 'sources': sources,
                **({'event_time': thought.metadata['event_time']} if thought.metadata.get('event_time') else {}),
                'support': self.offer([({'role': 'material', **self.engine._content(thought),
                                         **({'question_ground_candidate': True}
                                            if key in self.support_candidate_ids else {})},
                                        self.engine._basis(thought))])}

    def search(self, query, *, event_date=None):
        eligible = None if event_date is None else {
            row.id for row in self.selection.list_thoughts()
            if (row.metadata.get('event_time') or {}).get('date') == event_date
        }
        thoughts = (self.selection.search_text(query, limit=10) if eligible is None else
                    self.selection.search_text(query, limit=10, eligible_ids=eligible))
        self.thought_ids.update(thought.id for thought in thoughts)
        with self.engine.store.transaction() as db:
            rows = db.execute(
                'SELECT id,prompt,actor,scope,source,recorded_at,metadata FROM memory_raw_events '
                'WHERE id IN (SELECT value FROM json_each(?))',
                (json.dumps(self.selection.capture_event_ids()),)).fetchall()
        raw = {row['id']: row['prompt'] for row in rows
               if self.engine._raw_allowed(dict(row, metadata=json.loads(row['metadata'])))}
        sources = self.engine.candidates.rank_relevance(query, raw, limit=6) if raw else ()
        self.event_ids.update(source.id for source in sources)
        return {'thoughts': [{'id': row.id, 'version': row.version,
                              'questions': self.engine.question_texts(row),
                              **({'event_time': row.metadata['event_time']}
                                 if row.metadata.get('event_time') else {})} for row in thoughts],
                'sources': [source.id for source in sources]}

    def offer(self, packet):
        indexes = []
        for record, basis in packet:
            if 'thought_id' in basis:
                # Compare a live head only if this particular revision was current
                # when admitted. Explicit historical grounds stay historical.
                canonical = self.selection.thoughts.get(basis['thought_id'])
                if canonical is not None and canonical.version == basis['version']:
                    self.bound_heads.add((canonical.id, canonical.version))
            index = next((index for index, existing in enumerate(self.bases)
                          if existing == basis), None)
            if index is None:
                index = len(self.bases)
                self.records.append(record)
                self.bases.append(basis)
            indexes.append(index)
        catalog = self.catalog()
        return [catalog.wire[index] for index in indexes]

    def submit_duplicate_candidates(self, items, *, own_pair=None):
        from .processing_duplicates import PairReviewQueue, parse_candidates

        pairs = parse_candidates(items, self.opened, own_pair=own_pair)
        if pairs:
            from .thought_processing_selection import current_cohort
            cohort=current_cohort()
            session=self.selection._session_id or (cohort[0] if isinstance(cohort,tuple) and len(cohort)==1 else None)
            PairReviewQueue(self.engine.store).enqueue(pairs,session_id=session)

    def existing_answer(self, key):
        row = self.opened.get(key) if isinstance(key, str) else None
        if row is not None and row.id == self.question_parent_id:
            # A source-time snapshot can expose a historical parent as evidence,
            # but it is not a mutable target or a current reusable answer.
            head = self.selection.thoughts.get(row.id)
            if head is None or head.id != row.id or head.version != row.version:
                raise ModelError('historical question origin is evidence only')
        if (row is None
                or row.metadata.get('verification') != 'accepted'
                or self.engine._is_parallel_alternative(row) or not self.engine._fresh(row)):
            raise ModelError('selected answer is outside the admitted verified question')
        return row


@dataclass(frozen=True)
class PreparedProcessing:
    research: QuestionResearch
    origin: dict
    verified: tuple = ()
    target: object = None
    reused: object = None
    repeated_sources: tuple = ()
    question_origin: tuple | None = None
    whole_refresh: tuple | None = None
    answered_question: tuple | None = None

    def commit(self, *, _repeat_approval=None):
        from .processing_provenance import attach_repeat_source, publish_grounded_links
        from .thought_store import ThoughtConflict

        engine = self.research.engine
        canonical = self.research.selection.thoughts
        timing.answer_checkpoint('commit_version_guard')
        with engine.store.transaction(write=True) as db:
            if _repeat_approval is not None:
                from .native_assertion_check import _RepeatApproval
                if type(_repeat_approval) is not _RepeatApproval:
                    raise ModelError('invalid sealed repeat approval')
                _repeat_approval.assert_publication(db,self)
            previous = self.reused or self.target
            if previous is not None and canonical.get(previous.id) != previous:
                raise ThoughtConflict('semantic decision target changed after research')
            used = {(b['thought_id'], b['version']) for _, bases in self.verified
                    for b in bases if 'thought_id' in b}
            if self.reused is not None:
                used.update((b['thought_id'], b['version']) for b in self.reused.bases if 'thought_id' in b)
            for identity, expected in used & self.research.bound_heads:
                head = canonical.get(identity)
                if head is None or head.id != identity or head.version != expected:
                    raise ThoughtConflict('used semantic basis changed after research')
            if self.reused is not None:
                timing.answer_checkpoint('commit_reuse')
                thought = self.reused
                for basis in self.repeated_sources:
                    attach_repeat_source(canonical, thought, basis)
                if self.answered_question is not None:
                    canonical.save_answer_receipt(thought, *self.answered_question,
                                                   scopes=self.research.selection.context['scopes'])
            else:
                timing.answer_checkpoint('commit_publish')
                thought = engine._publish(self.verified, origin=self.origin,
                                          target=self.target, rebuild=False,
                                          whole_refresh=self.whole_refresh)[0]
            timing.answer_checkpoint('commit_links_or_finish')
            if self.reused is None or self.question_origin is not None:
                publish_grounded_links(canonical, thought, question_origin=self.question_origin, previous=self.target)
            if (self.target is not None and thought.id == self.target.id
                    and self.research.assertion is None and self.whole_refresh is None):
                from .processing_dependencies import enqueue_semantic_dependents
                enqueue_semantic_dependents(canonical, self.target, thought)
            return thought


def answer_with_research(engine, question, cycle_factory, *, session_id=None,
                         source_event_id=None, context_limit=8, source_thought=None):
    return _prepare_processing(engine, question, cycle_factory, session_id=session_id,
        source_event_id=source_event_id, context_limit=context_limit,
        source_thought=source_thought).commit()


def prepare_assertion(engine, event, verified_pair, cycle_factory, *, context_limit=8):
    from .thought_engine import ThoughtEngine
    from .thought_selection import ThoughtSelection

    from .batch_attempt_diagnostics import boundary
    boundary('ordinary_source_binding')
    draft, bases = verified_pair
    required = tuple(b for b in bases if b.get('event_id') == event.id and b.get('span')
                     and b.get('meaning'))
    if not required:
        raise ModelError('verified assertion requires exact evidence from its original utterance')
    selection = ThoughtSelection(engine.thoughts, scope=event.scope,
        recorded_as_of=event.recorded_at, session_id=event.session_id, capture_bound=True,
        agent_bound=True, lexical_retrieval=engine.retrieval, source_time=True)
    selected = ThoughtEngine(selection, engine.model, engine.candidates, retrieval=engine.retrieval)
    selected._emit = engine._emit
    origin = dict(engine._source_packet(event)[2], scope=event.scope)
    boundary('ordinary_prepare')
    return _prepare_processing(selected, draft['text'], cycle_factory, session_id=event.session_id,
        source_event_id=event.id, context_limit=context_limit,
        assertion=(draft, tuple(bases), required), origin=origin)


def _keeps_verified_event_time(candidate, proposed):
    """A repeat must not silently discard newly established calendar precision."""
    return proposed is None or all(
        (candidate or {}).get(key) == value for key, value in proposed.items() if value is not None
    )


def _keeps_verified_relationships(candidate, proposed_bases):
    existing = {(basis.get('thought_id'), basis.get('version')) for basis in candidate.bases}
    return all(
        basis.get('thought_id') is None or (basis['thought_id'], basis['version']) in existing
        for basis in proposed_bases
    )


def _keeps_current_answer_review(candidate, draft, draft_bases):
    """An already mapped label is only a route to text checked in this run."""
    return (candidate.text == draft['text']
            and _keeps_verified_event_time(candidate.metadata.get('event_time'), draft.get('event_time'))
            and _keeps_verified_relationships(candidate, draft_bases))


def _prepare_processing(engine, question, cycle_factory, *, session_id=None,
                        source_event_id=None, context_limit=8, source_thought=None,
                        assertion=None, origin=None):
    asked = question
    asked_question = question = semantic_text(question, 'question')
    research = QuestionResearch(engine, question, assertion=assertion)
    origin = origin or {'kind': 'inference'}
    if source_thought is not None:
        if (not source_event_id or not isinstance(source_thought, (tuple, list))
                or len(source_thought) != 2 or not isinstance(source_thought[0], str)
                or type(source_thought[1]) is not int or source_thought[1] < 1):
            raise ValueError('question origin requires an admitted raw source and exact thought version')
        linked = research.selection.thoughts.get(*source_thought)
        if (not research.selection.permits_capture_event(source_event_id)
                or linked is None or linked.origin.get('event_id') != source_event_id
                or linked.origin.get('kind') != 'source_interpretation'
                or not any(b.get('event_id') == source_event_id for b in linked.bases)):
            raise PermissionError('question origin is outside the admitted source thought')
    from .event_time import different_days

    assertion_time = assertion[0].get('event_time') if assertion else None

    def reused(row):
        return PreparedProcessing(research, origin, reused=row,
            repeated_sources=assertion[2] if assertion else (), question_origin=source_thought,
            answered_question=(asked, question) if not assertion and asked.strip() not in
                              engine.question_texts(row) else None)
    research.seed_context(session_id, source_event_id, context_limit)
    if assertion:
        exact = research.offer([({'role': 'source', 'text': b['meaning'],
                                  'dialogue_context': 'verified_assertion_basis'}, b)
                                for b in assertion[2]])
        research.initial_context = [*exact, *research.initial_context]
    research.seed_support_candidates(source_event_id, source_thought)
    if not assertion and source_event_id is None and source_thought is None:
        research.seed_unbound_support()
    research.seed_candidates(source_event_id, source_thought)
    if assertion:
        research.seed_assertion_candidates()
    from .batch_attempt_diagnostics import boundary
    adapter = FrozenSingleSource(engine, cycle_factory)
    if assertion:
        boundary('ordinary_research')
    with cycle_factory() as cycle:
        if source_event_id is not None:
            engine._emit('capture_query_successor_shortlist', source_event_id=source_event_id,
                         candidate_ids=[item['thought_id'] for item in research.successor_candidates])
        try:
            body, envelope = cycle.research(research)
        finally:
            research.seal()
        if type(body) is not dict:
            raise ModelError('invalid capture question decision')
        body = dict(body)
        research.submit_duplicate_candidates(body.pop('duplicate_candidates', ()))
        resolved = body.pop('resolved_question', None)
        if resolved is not None:
            question = semantic_text(resolved, 'resolved question')
        key = body.pop('reuse_id', None)
        reviewed_repeat = None
        if key is not None:
            try:
                candidate = research.existing_answer(key)
            except ModelError:
                candidate = None
            if candidate is not None and assertion and different_days(
                    assertion_time, candidate.metadata.get('event_time')):
                candidate = None
            if candidate is not None:
                if not assertion and question in engine.question_texts(candidate):
                    fast = getattr(cycle,'verify_exact_reuse',None)
                    exact = {'id':candidate.id,'version':candidate.version,
                             'question':candidate.question,'text':candidate.text,
                             **({'event_time': candidate.metadata['event_time']} if candidate.metadata.get('event_time') else {})}
                    if fast is None or fast(envelope,question,exact):
                        engine._emit('reuse', thought=engine._basis(candidate), reason='reviewed exact contextual question')
                        return reused(candidate)
                    candidate = None
            if candidate is not None:
                if 'thoughts' not in body and not assertion and not hasattr(cycle, 'verify_target'):
                    raise ModelError('selected answer is outside the admitted verified question')
                verdict = cycle.verify_target(envelope, question, {
                    'id': candidate.id, 'version': candidate.version,
                    'question': candidate.question, 'text': candidate.text,
                    **({'event_time': candidate.metadata['event_time']} if candidate.metadata.get('event_time') else {}),
                }, (body.get('thoughts') or [assertion[0] if assertion else {}])[0], reuse=True,
                    **({'assertion': True} if assertion else {}))
                if verdict == 'same' and (not assertion or (not body.get('thoughts')
                        and _keeps_verified_event_time(candidate.metadata.get('event_time'), assertion_time))):
                    # A reviewed fallback may carry exact newly grounded context that a reuse
                    # would discard. Bind its support before deciding on that assertion.
                    engine._emit('reuse', thought=engine._basis(candidate), reason='verified paraphrase')
                    return reused(candidate)
                if verdict == 'same' and assertion:
                    reviewed_repeat = candidate
        if key is not None and 'thoughts' not in body:
            if assertion:
                body = {}
            elif hasattr(cycle, 'complete_from_frozen'):
                body = cycle.complete_from_frozen(envelope, question)
                if isinstance(body,dict):
                    body = {k:v for k,v in body.items() if k!='duplicate_candidates'}
                if not isinstance(body, dict) or set(body) != {'thoughts', 'needs_detail'}:
                    raise ModelError('sealed completion must produce a draft or explicit lack of evidence')
            else:
                raise ModelError('selected answer is outside the admitted verified question')
        target_id = body.pop('target_id', None)
        if assertion and not body.get('thoughts'):
            # The extracted draft has already been independently verified.
            verified = [(dict(assertion[0]), list(assertion[1]))]
        elif target_id is None and body == {'thoughts': [], 'needs_detail': None}:
            from .thought_engine import empty_material
            raise empty_material('No relevant evidence was found in admitted materials.')
        if (target_id is not None and target_id == research.question_parent_id
                and research.historical_origin(research.opened.get(target_id))):
            target_id = None
        target = research.existing_answer(target_id) if target_id is not None else None
        draft = body
        engine._emit('capture_query_frozen', snapshot_sha256=envelope.digest)
        if assertion:
            boundary('ordinary_reviewer')
        if not assertion or body.get('thoughts'):
            if assertion and len(body['thoughts']) != 1:
                raise ModelError('assertion processing requires one draft')
            verified = adapter.review(cycle, envelope, research.catalog(), draft,
                                      question=None if assertion else question, answer_scope=not assertion)
        if assertion:
            boundary('ordinary_result')
            if len(verified) != 1:
                raise ModelError('assertion review did not retain exactly one grounded draft')
            draft, bases = verified[0]
            if assertion_time is not None and 'event_time' not in draft:
                draft = dict(draft, event_time=assertion_time)
            verified = [(draft, list(bases))]
            # Do not let general dialogue evidence replace the actual assertion.
            for basis in assertion[2]:
                if basis not in verified[0][1]:
                    verified[0][1].append(basis)
        timing.answer_checkpoint('post_bind_reuse')
        if not assertion and target is None and len(verified) == 1:
            basis_ids = research.raw_anchors(verified[0][1])
            for offered in research.reuse_candidates:
                if offered['thought_id'] == key:
                    continue
                candidate = research.existing_answer(offered['thought_id'])
                parent_match = (source_thought is not None and
                                (candidate.id, candidate.version) == tuple(source_thought))
                if not parent_match and not (research.raw_anchors(candidate.bases) & basis_ids):
                    continue
                draft, draft_bases = verified[0]
                if (not parent_match and question in engine.question_texts(candidate)
                        and candidate.text == draft['text']):
                    # The saved wording locates the target; it never certifies it.
                    # Exact reuse without another review only returns the very text
                    # independently approved above for this question, with its bases.
                    if not _keeps_current_answer_review(candidate, draft, draft_bases):
                        continue
                    admission = 'same_currently_reviewed_answer'
                elif cycle.verify_target(envelope, question, {
                            'id': candidate.id, 'version': candidate.version,
                            'question': candidate.question, 'text': candidate.text,
                    **({'event_time': candidate.metadata['event_time']} if candidate.metadata.get('event_time') else {}),
                        }, draft, reuse=True) == 'same':
                    admission = 'target_answer_review'
                else:
                    continue
                engine._emit('reuse', thought=engine._basis(candidate),
                             reason='same accepted answer in frozen dialogue evidence', admission=admission)
                return reused(candidate)
        if reviewed_repeat is not None:
            # Fallback support was independently reviewed above; a genuine repeat can stay
            # unchanged, but a newly evidenced edge must reach the same card.
            if (_keeps_verified_event_time(reviewed_repeat.metadata.get('event_time'), verified[0][0].get('event_time'))
                    and _keeps_verified_relationships(reviewed_repeat, verified[0][1])):
                return reused(reviewed_repeat)
            target = reviewed_repeat
        timing.answer_checkpoint('post_bind_target')
        if target is not None:
            verdict = 'same' if target is reviewed_repeat else cycle.verify_target(envelope, question, {
                'id': target.id, 'version': target.version,
                'question': target.question, 'text': target.text,
                **({'event_time': target.metadata['event_time']} if target.metadata.get('event_time') else {}),
            }, verified[0][0] if len(verified) == 1 else {},
                **({'assertion': True} if assertion else {}))
            if verdict == 'ambiguous':
                raise ModelError('answer update subject is ambiguous')
            if verdict == 'different':
                target = None
            elif assertion:
                if (target.text == verified[0][0]['text']
                        and _keeps_verified_event_time(target.metadata.get('event_time'), verified[0][0].get('event_time'))
                        and _keeps_verified_relationships(target, verified[0][1])):
                    return reused(target)
                if not any(b.get('thought_id') == target.id and b.get('version') == target.version
                           for b in verified[0][1]):
                    verified[0][1].append(engine._basis(target))
                if target.question:
                    verified[0][0]['question'] = target.question
        if target is None and source_event_id is not None and len(verified) == 1 and research.successor_candidates:
            current_draft, bases = verified[0]
            trigger = next((basis for basis in bases if basis.get('event_id') == source_event_id), None)
            if trigger is not None:
                candidates = {item['thought_id']: item for item in research.successor_candidates}
                successor = cycle.verify_successor(envelope, question, current_draft, list(candidates.values()),
                                                  source_event_id, trigger['meaning'],
                                                  **({'assertion': True} if assertion else {}))
                engine._emit('capture_query_successor_review', source_event_id=source_event_id,
                             selected_id=successor)
                if successor is not None:
                    if successor not in candidates:
                        raise ModelError('answer successor selected an unadmitted target')
                    target = research.existing_answer(successor)
                    if not any(b.get('thought_id') == target.id and b.get('version') == target.version for b in bases):
                        bases = [*bases, engine._basis(target)]
                    verified = [(dict(current_draft, question=target.question or (current_draft.get('question') if assertion else question)), bases)]
        if target is not None:
            if len(verified) != 1:
                raise ModelError('answer update must have exactly one verified draft')
            draft, bases = verified[0]
            has_previous = any(b.get('thought_id') == target.id and b.get('version') == target.version
                               for b in bases)
            has_raw = any('event_id' in b for b in bases)
            if not assertion and research.has_question_update_source(bases, source_event_id, target):
                # The exact independently reviewed target is historical provenance,
                # not an additional evidence option or a new raw citation.
                if not has_previous:
                    verified = [(draft, [*bases, engine._basis(target)])]
            elif not (has_previous and has_raw):
                raise ModelError('answer update must cite its existing version and source evidence')
        if assertion and target is not None and hasattr(cycle, 'revise_assertion'):
            # The reviewer already confirmed identity; a change fragment is not the whole new version.
            draft, bases = verified[0]
            excerpts = [b['meaning'] for b in bases if b.get('event_id') == source_event_id
                        and isinstance(b.get('meaning'), str)]
            if not excerpts:
                raise ModelError('complete assertion revision requires exact new-source excerpts')
            prior = {'text':target.text, 'version':target.version,
                     'event_time':target.metadata.get('event_time')}
            earlier={i:b for i,b in enumerate(bases) if 'event_id' in b and b['event_id']!=source_event_id}
            from .frozen_application_cycle import FrozenApplicationCycle
            if earlier and type(cycle) is FrozenApplicationCycle:
                def quote(option,basis):
                    if not (basis.get('span') and isinstance(basis.get('meaning'),str)):
                        raise ModelError('ordinary revision requires an exact evidence fragment')
                    return dict(option=option,event_id=basis['event_id'],span=dict(basis['span']),
                                text=basis['meaning'])
                sources=dict(
                    current=[quote(i,b) for i,b in enumerate(bases) if b.get('event_id')==source_event_id],
                    earlier=[quote(i,b) for i,b in earlier.items()],
                    predecessor=dict(thought_id=target.id,version=target.version,role='history'))
                revision=cycle.revise_assertion(envelope,prior,draft,excerpts,revision_sources=sources)
                retained={row['option'] for row in revision['retained_earlier']}
                # Current evidence and exact thought pins are independent of this
                # selection; only Main's independently approved earlier choices apply.
                bases=[b for i,b in enumerate(bases) if i not in earlier or i in retained]
            else:
                revision = cycle.revise_assertion(envelope, prior, draft, excerpts)
            completed = dict(draft, text=revision['text'])
            if not completed.get('event_time') and revision['retain_previous_time'] and prior['event_time']:
                completed['event_time'] = prior['event_time']
            verified = [(completed, bases)]
    timing.answer_checkpoint('post_bind_finalize')
    if not assertion and source_thought is not None and target is None and len(verified) == 1:
        draft, bases = verified[0]
        same = research.matching_sibling_answer(question, draft, bases, source_event_id,
                                                excluded=(key, target_id))
        if same is not None:
            engine._emit('reuse', thought=engine._basis(same), reason='exact grounded sibling answer')
            return reused(same)
    if not assertion and target is None:
        # Contextual resolution can guide research and reuse, not change what
        # was asked on a newly published answer.
        verified = [(dict(draft, question=asked_question), bases) for draft, bases in verified]
    if assertion and target is not None:
        # The original ownership remains discoverable after a version update;
        # the new utterance is carried as exact, versioned evidence.
        origin = dict(target.origin)
    return PreparedProcessing(research, origin, verified=tuple(verified), target=target,
                              question_origin=source_thought)
