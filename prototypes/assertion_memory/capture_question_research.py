"""Read-only research for an admitted capture question, owned by its generator."""
import json
from dataclasses import dataclass
from threading import Lock

from .frozen_application_cycle import frozen_capture_tool
from .frozen_single_source import FrozenSingleSource
from .frozen_source_envelope import FrozenSourceEnvelope
from .model import ModelError, SemanticUnavailable
from .thought_engine_contract import semantic_text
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
        self.initial_context = []
        self.reuse_candidates = []
        self.successor_candidates = []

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

    def seed_candidates(self, source_event_id):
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
            raw_ids = {b['event_id'] for b in row.bases if 'event_id' in b
                       and self.selection.permits_capture_event(b['event_id'])}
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

        if for_reuse:
            add(self.selection.search_text(self.question, limit=10, eligible_ids=for_reuse),
                self.reuse_candidates, 2)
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
                    return {**result, 'result': {'tools': [] if closed else [frozen_capture_tool()]}}
                params = message.get('params')
                if (not closed and self.remaining and message.get('method') == 'tools/call'
                        and isinstance(params, dict) and params.get('name') == 'frozen_capture'
                        and isinstance(params.get('arguments'), dict)):
                    self.remaining -= 1
                    data = self.read(params['arguments'])
                    if data is not None:
                        return {**result, 'result': {'content': [
                            {'type': 'text', 'text': json.dumps(data, ensure_ascii=False)}]}}
            return {**result, 'error': {'code': -32602, 'message': 'Tool not available'}}

    def read(self, args):
        action = args.get('action')
        if action == 'search' and set(args) == {'action', 'query'}:
            query = args['query']
            if isinstance(query, str) and query.strip() and len(query) <= 1000:
                return self.search(query)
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
                'support': self.offer([({'role': 'material', **self.engine._content(thought)},
                                        self.engine._basis(thought))])}

    def search(self, query):
        thoughts = self.selection.search_text(query, limit=10)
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
                              'questions': self.engine.question_texts(row)} for row in thoughts],
                'sources': [source.id for source in sources]}

    def offer(self, packet):
        indexes = []
        for record, basis in packet:
            index = next((index for index, existing in enumerate(self.bases)
                          if existing == basis), None)
            if index is None:
                index = len(self.bases)
                self.records.append(record)
                self.bases.append(basis)
            indexes.append(index)
        catalog = self.catalog()
        return [catalog.wire[index] for index in indexes]

    def existing_answer(self, key):
        row = self.opened.get(key) if isinstance(key, str) else None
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

    def commit(self):
        from .processing_provenance import attach_repeat_source, publish_grounded_links
        from .thought_store import ThoughtConflict

        engine = self.research.engine
        canonical = self.research.selection.thoughts
        with engine.store.transaction(write=True):
            previous = self.reused or self.target
            if previous is not None and canonical.get(previous.id) != previous:
                raise ThoughtConflict('semantic decision target changed after research')
            if self.reused is not None:
                thought = self.reused
                for basis in self.repeated_sources:
                    attach_repeat_source(canonical, thought, basis)
            else:
                thought = engine._publish(self.verified, origin=self.origin,
                                          target=self.target, rebuild=False,
                                          whole_refresh=self.whole_refresh)[0]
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
    origin = engine._source_packet(event)[2]
    return _prepare_processing(selected, draft['text'], cycle_factory, session_id=event.session_id,
        source_event_id=event.id, context_limit=context_limit,
        assertion=(draft, tuple(bases), required), origin=origin)


def _prepare_processing(engine, question, cycle_factory, *, session_id=None,
                        source_event_id=None, context_limit=8, source_thought=None,
                        assertion=None, origin=None):
    question = semantic_text(question, 'question')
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
    def reused(row):
        return PreparedProcessing(research, origin, reused=row,
            repeated_sources=assertion[2] if assertion else (), question_origin=source_thought)
    research.seed_context(session_id, source_event_id, context_limit)
    research.seed_candidates(source_event_id)
    if assertion:
        exact = research.offer([({'role': 'source', 'text': b['meaning'],
                                  'dialogue_context': 'verified_assertion_basis'}, b)
                                for b in assertion[2]])
        research.initial_context = [*exact, *research.initial_context]
        research.seed_assertion_candidates()
    adapter = FrozenSingleSource(engine, cycle_factory)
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
        resolved = body.pop('resolved_question', None)
        if resolved is not None:
            question = semantic_text(resolved, 'resolved question')
        key = body.pop('reuse_id', None)
        if key is not None:
            try:
                candidate = research.existing_answer(key)
            except ModelError:
                candidate = None
            if candidate is not None:
                if not assertion and question in engine.question_texts(candidate):
                    engine._emit('reuse', thought=engine._basis(candidate), reason='agent selected admitted answer')
                    return reused(candidate)
                if 'thoughts' not in body and not assertion and not hasattr(cycle, 'verify_target'):
                    raise ModelError('selected answer is outside the admitted verified question')
                verdict = cycle.verify_target(envelope, question, {
                    'id': candidate.id, 'version': candidate.version,
                    'question': candidate.question, 'text': candidate.text,
                }, (body.get('thoughts') or [assertion[0] if assertion else {}])[0], reuse=True,
                    **({'assertion': True} if assertion else {}))
                if verdict == 'same':
                    engine._emit('reuse', thought=engine._basis(candidate), reason='verified paraphrase')
                    return reused(candidate)
        if key is not None and 'thoughts' not in body:
            if assertion:
                body = {}
            elif hasattr(cycle, 'complete_from_frozen'):
                body = cycle.complete_from_frozen(envelope, question)
                if not isinstance(body, dict) or set(body) != {'thoughts', 'needs_detail'}:
                    raise ModelError('sealed completion must produce a draft or explicit lack of evidence')
            else:
                raise ModelError('selected answer is outside the admitted verified question')
        if assertion and not body.get('thoughts'):
            # The extracted draft has already been independently verified.
            verified = [(dict(assertion[0]), list(assertion[1]))]
        elif body == {'thoughts': [], 'needs_detail': None}:
            gap = SemanticUnavailable('No relevant evidence was found in admitted materials.')
            gap.empty_ground = True
            raise gap
        target = research.existing_answer(body['target_id']) if 'target_id' in body else None
        draft = {key: value for key, value in body.items() if key != 'target_id'}
        engine._emit('capture_query_frozen', snapshot_sha256=envelope.digest)
        if not assertion or body.get('thoughts'):
            if assertion and len(body['thoughts']) != 1:
                raise ModelError('assertion processing requires one draft')
            verified = adapter.review(cycle, envelope, research.catalog(), draft,
                                      question=None if assertion else question)
        if assertion:
            if len(verified) != 1:
                raise ModelError('assertion review did not retain exactly one grounded draft')
            draft, bases = verified[0]
            verified = [(draft, list(bases))]
            # Do not let general dialogue evidence replace the actual assertion.
            for basis in assertion[2]:
                if basis not in verified[0][1]:
                    verified[0][1].append(basis)
        if not assertion and target is None and len(verified) == 1:
            basis_ids = {basis.get('event_id') for basis in verified[0][1] if 'event_id' in basis}
            for offered in research.reuse_candidates:
                if offered['thought_id'] == key:
                    continue
                candidate = research.existing_answer(offered['thought_id'])
                if not any(b.get('event_id') in basis_ids for b in candidate.bases):
                    continue
                if (question in engine.question_texts(candidate) and candidate.text == verified[0][0]['text']
                        or cycle.verify_target(envelope, question, {
                            'id': candidate.id, 'version': candidate.version,
                            'question': candidate.question, 'text': candidate.text,
                        }, verified[0][0], reuse=True) == 'same'):
                    engine._emit('reuse', thought=engine._basis(candidate),
                                 reason='same accepted answer in frozen dialogue evidence')
                    return reused(candidate)
        if target is not None:
            verdict = cycle.verify_target(envelope, question, {
                'id': target.id, 'version': target.version,
                'question': target.question, 'text': target.text,
            }, verified[0][0] if len(verified) == 1 else {},
                **({'assertion': True} if assertion else {}))
            if verdict == 'ambiguous':
                raise ModelError('answer update subject is ambiguous')
            if verdict == 'different':
                target = None
            elif assertion:
                if target.text == verified[0][0]['text']:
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
        if target is not None and (len(verified) != 1 or not all(
                any(basis.get('thought_id') == target.id and basis.get('version') == target.version
                    for basis in bases) and any('event_id' in basis for basis in bases)
                for _, bases in verified)):
            raise ModelError('answer update must cite its existing version and source evidence')
    if assertion and target is not None:
        # The original ownership remains discoverable after a version update;
        # the new utterance is carried as exact, versioned evidence.
        origin = dict(target.origin)
    return PreparedProcessing(research, origin, verified=tuple(verified), target=target,
                              question_origin=source_thought)
