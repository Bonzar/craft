"""Leased canonical intake and separate coalesced thought consolidation."""
from __future__ import annotations
import fcntl
import hashlib
import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from time import sleep
from uuid import uuid4

from .processing_control import paused as processing_paused
from .model import check_processing_cancelled, format_prompt
from .diagnostic_privacy import diagnostic_scope, restricted, ProtectedContextError
from .queue import _Claim, _event, LeaseLost
from .thought_store import ThoughtConflict, publication_guard, same_meaning_version
from .thought_worker_queue import ThoughtWorkQueue
from .thought_answering import can_refresh, refresh_thought
from .source_extraction import (CanonicalSourceExtractor, SourceExtractorFactory,
    ClaimBoundSourceExtractorFactory, SourceExtractionRequest)
from .thought_processing_selection import (normalize_session_ids,source_predicate,processing_cohort,
    canonical_session_id,processing_deadline)


class _Replay:
    """Persist consumed steps, keeping an unvalidated final reply provisional."""
    def __init__(self, provider, cached, save, renew, identity, invalidate=None, *, on_reuse=None):
        self.provider, self.cached, self.save, self.renew = provider, cached, save, renew
        self.identity, self.pending, self.seen = identity, None, set()
        self.steps,self.invalidate=[],invalidate
        self.on_reuse=on_reuse
        self.prefix = 'thought-replay:' + hashlib.sha256(json.dumps(identity[:2],sort_keys=True).encode()).hexdigest() + ':'

    def __call__(self, request):
        if restricted():
            # Never persist/reuse model bodies influenced by foreign context.
            self.pending=None
            self.renew()
            return self.provider(request)
        key = self.prefix + hashlib.sha256(json.dumps(
            [self.identity, format_prompt(request), request.cache_context], sort_keys=True).encode()).hexdigest()
        if self.pending is not None and self.pending[0] == key:
            self.pending = None
        else:
            self.confirm()
        body = None if key in self.seen else self.cached(key)
        self.seen.add(key)
        self.steps.append((key,request.task))
        self.renew()
        if body is not None:
            if self.on_reuse is not None:
                self.on_reuse(request,body,key)
            return body
        body = self.provider(request)
        if isinstance(body, str) and body.strip():
            self.pending = (key, body)
        return body

    def reject_construct(self, *, source_batch=False):
        constructs=[index for index,(_,task) in enumerate(self.steps) if task=='Construct thought']
        if not constructs:
            self.discard_provisional()
            return
        start=constructs[0] if source_batch else constructs[-1]
        keys={key for key,_ in self.steps[start:]}
        self.pending=None
        if self.invalidate is not None:self.invalidate(keys)
        self.seen.difference_update(keys)
        self.steps=self.steps[:start]

    def discard_provisional(self):
        self.pending = None

    def confirm(self):
        if restricted():
            self.pending=None
            return
        if self.pending is not None:
            self.save(*self.pending)
            self.pending = None

    def clear(self, connection, table):
        if table not in ('memory_refresh_generations','memory_thought_generations'):
            raise ValueError('unknown semantic replay cache')
        connection.execute('DELETE FROM '+table+' WHERE request_key LIKE ?', (self.prefix+'%',))


class _SourceAttemptLease:
    """In-process check only; cannot renew, publish, or return a database handle."""
    def __init__(self, queue, claim):
        import threading
        self._owner = threading.get_ident()
        self._queue, self._claim = queue, claim
        self._open = True

    def ensure_active(self):
        import threading
        if not self._open or self._owner != threading.get_ident():
            raise LeaseLost('source extraction capability closed or on the wrong thread')
        with self._queue.store.transaction() as db:
            self._queue._assert_owned(db, self._claim)

    def check_reader_snapshot(self, db, path):
        """Trusted holder-side check for a separate query-only connection."""
        from pathlib import Path
        if (not self._open or self._queue.store.path == ':memory:' or
                Path(path).resolve() != Path(self._queue.store.path).resolve()):
            raise LeaseLost('source extraction reader is outside its source store')
        self._queue._assert_owned(db, self._claim)
        source=db.execute('SELECT event_id,status FROM memory_capture_jobs WHERE id=?',
                          (self._claim.job.id,)).fetchone()
        if source is None or source[0]!=self._claim.job.event_id or source[1]!='running':
            raise LeaseLost('source extraction no longer owns a running source')

    def close(self):
        self._open = False


class ThoughtWorker:
    def __init__(self, queue, engine, *, lane='all', lock_owned=False,
                 claim_observer=None, context_limit=8, context_characters=12000, processing_session_ids=None,
                 is_pausing=None, source_extractor_factory: SourceExtractorFactory = CanonicalSourceExtractor,
                 claim_bound_source_extractor_factory: ClaimBoundSourceExtractorFactory | None = None,
                 owner_correction_entitlement=None,owner_correction_authority=None):
        if engine.store is not queue.store:
            raise ValueError('thought worker and raw queue must share a MemoryStore')
        if lane not in ('all', 'source', 'maintenance') or type(lock_owned) is not bool:
            raise ValueError('valid thought worker lane and lock ownership required')
        if type(context_limit) is not int or context_limit < 0 or type(context_characters) is not int or context_characters < 1:
            raise ValueError('positive bounded context limits required')
        self.queue, self.engine, self.model = queue, engine, engine.model
        self.lane, self.lock_owned, self.claim_observer = lane, lock_owned, claim_observer
        self.context_limit, self.context_characters = context_limit, context_characters
        self.processing_session_ids = normalize_session_ids(processing_session_ids)
        self.work = ThoughtWorkQueue(queue,self.processing_session_ids)
        from .correction_entitlement import CorrectionEntitlement
        if owner_correction_entitlement is not None and type(owner_correction_entitlement) is not CorrectionEntitlement:
            raise ValueError('Expected admitted correction refresh entitlement')
        if owner_correction_authority is not None and not callable(owner_correction_authority):
            raise ValueError('Expected protected correction authority reader')
        self.owner_correction_entitlement=owner_correction_entitlement
        self.owner_correction_authority=owner_correction_authority
        self.is_paused = False
        self.is_pausing = is_pausing
        if (claim_bound_source_extractor_factory is not None and
                (not callable(claim_bound_source_extractor_factory) or
                 source_extractor_factory is not CanonicalSourceExtractor)):
            raise ValueError('provide exactly one custom source extractor factory')
        self.source_extractor_factory = source_extractor_factory
        self.claim_bound_source_extractor_factory = claim_bound_source_extractor_factory

    @contextmanager
    def _lock(self):
        if self.lock_owned or self.queue.store.path == ':memory:':
            yield True
            return
        path = Path(self.queue.store.path + '.worker.lock')
        with path.open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _notify(self, event, kind, identity, token):
        if self.claim_observer is not None:
            self.claim_observer(event, kind, identity, token)

    def run_once(self):
        if self.engine.model is None and self.engine.gateway is None:
            return None
        with self._lock() as owned:
            self.is_paused = not owned
            if not owned:
                return None
            if self.lane != 'maintenance':
                claim = self._claim_source()
                if claim is not None:
                    return self._source(claim)
            if self.lane != 'source':
                task = self.work.claim(is_pausing=self.is_pausing)
                if task is not None:
                    return self._consolidate(task)
                return self._next_pair_review()
        return None

    def _next_pair_review(self):
        return None

    def _claim_source(self, *, event_id=None, capture_batch_id=None):
        with self.queue.store.transaction(write=True) as c:
            # SQLite write admission may have waited past the pause request.
            if processing_paused(c) or (self.is_pausing is not None and self.is_pausing()):
                return None
            now = self.queue._time()
            from .thought_processing_selection import source_claim_predicate
            eligible,args = (source_claim_predicate(c,self.processing_session_ids) if capture_batch_id is None
                             else source_predicate(self.processing_session_ids,'e',db=c))
            if capture_batch_id is None:
                eligible += " AND json_extract(e.metadata,'$.capture_batch_id') IS NULL"
            else:
                eligible += " AND json_extract(e.metadata,'$.capture_batch_id')=?"
                args = [*args,capture_batch_id]
            if event_id is not None:
                eligible += ' AND e.id=?'
                args = [*args, event_id]
            if self.claim_bound_source_extractor_factory is None:
                c.execute("UPDATE memory_capture_jobs AS j SET status='failed',lease_token=NULL,lease_until=NULL,"
                    "error='Thought source lease expired too many times' WHERE event_id IS NOT NULL "
                    "AND status='running' AND lease_until<=? AND attempts>=? AND EXISTS(SELECT 1 FROM memory_raw_events e "
                    'WHERE e.id=j.event_id AND '+eligible+')',(now,self.queue._max_attempts,*args))
            row = c.execute("SELECT j.id FROM memory_capture_jobs j JOIN memory_raw_events e ON e.id=j.event_id "
                "WHERE ((j.status='pending' AND j.available_at<=?) OR (j.status='running' AND j.lease_until<=?) "
                "OR j.status='waiting_model') AND "+eligible+" ORDER BY j.available_at,j.id LIMIT 1",(now,now,*args)).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            c.execute("UPDATE memory_capture_jobs SET status='running',attempts=attempts+1,"
                "lease_token=?,lease_until=?,updated_at=? WHERE id=?",
                (token, self.queue._time(self.queue._lease_seconds), now, row[0]))
            return _Claim(self.queue.get(row[0]), token)

    def _context(self, event):
        with self.queue.store.transaction() as c:
            target = c.execute('SELECT e.rowid,p.position FROM memory_raw_events e '
                'LEFT JOIN memory_event_positions p ON p.event_id=e.id WHERE e.id=?', (event.id,)).fetchone()
            column = 'e.rowid' if target['position'] is None else 'p.position'
            cutoff = target['rowid'] if target['position'] is None else target['position']
            from .thought_source_policy import eligible_sql
            eligibility, arguments = eligible_sql('e')
            session, session_arguments = source_predicate((canonical_session_id(event),), 'e')
            rows = c.execute(f'SELECT e.*,j.status,{column} AS context_position FROM memory_raw_events e JOIN memory_capture_jobs j ON j.event_id=e.id '
                'LEFT JOIN memory_event_positions p ON p.event_id=e.id WHERE e.session_id=? AND e.scope=? '
                f'AND {column}<? AND {session} AND {eligibility} ORDER BY {column} DESC,e.rowid DESC LIMIT ?',
                (event.session_id, event.scope, cutoff, *session_arguments, *arguments, self.context_limit + 1)).fetchall()
        context, omitted, size = [], [], 0
        for row in rows[:self.context_limit]:
            reason = ('unverified_origin' if row['status'] == 'waiting_origin' else
                      'character_budget' if size + len(row['prompt']) > self.context_characters else None)
            if reason is not None:
                omitted.append({'event_id': row['id'], 'reason': reason})
                continue
            context.append(_event(row))
            size += len(row['prompt'])
        overflow = rows[self.context_limit:]
        omitted.extend({'event_id': row['id'], 'reason': 'event_budget'} for row in overflow)
        context.reverse()
        emit = getattr(self.engine, '_emit', None)
        if emit is not None:
            emit('worker_context', event_id=event.id, selected=[{'event_id': row.id} for row in context],
                omitted=omitted, earlier_uninspected=bool(overflow), complete_context=not omitted,
                boundary={'order': column, 'before': cutoff,
                          'oldest_examined': rows[-1]['context_position'] if rows else None},
                limits={'events': self.context_limit, 'characters': self.context_characters},
                source_policy='codex-visible-dialogue-only-v1', excluded_source_kinds='automatic tools/private channels filtered before budget')
        return context

    @contextmanager
    def _processing(self, identity, guard, renew, cached, save, *, on_publish=None):
        original = self.engine.gateway
        provider = self.engine.model
        def invoke(request):
            bindings = json.loads(request.cache_context)['bindings']
            return original(request.task, request, tuple(bindings)) if original else provider(request)
        def invalidate(keys):
            with self.queue.store.transaction(write=True) as c:
                guard(c)
                for table in ('memory_refresh_generations','memory_thought_generations'):
                    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                        c.execute('DELETE FROM '+table+' WHERE request_key IN (SELECT value FROM json_each(?))',(json.dumps(sorted(keys)),))
        def reused(request,body,key):
            self.engine._emit('model_step_reused',source_call_id=None,request_key=key,
                request_hash=hashlib.sha256(format_prompt(request).encode()).hexdigest(),
                response_hash=hashlib.sha256(body.encode()).hexdigest(),
                cached_bindings=json.loads(request.cache_context)['bindings'])
        replay = _Replay(invoke, cached, save, renew, identity, invalidate, on_reuse=reused)
        def gateway(task, request, bindings):
            context = {'bindings': bindings, 'original': request.cache_context}
            return replay(replace(request, cache_context=json.dumps(context, sort_keys=True)))
        gateway.discard_provisional = replay.discard_provisional
        gateway.reject_construct = replay.reject_construct
        self.engine.gateway = gateway
        try:
            with publication_guard(guard, on_publish=on_publish):
                yield replay
        finally:
            self.engine.gateway = original

    def _source(self, claim):
        event = self.queue.get_event(claim.job.event_id)
        sessions = (canonical_session_id(event),) if event is not None else None
        with processing_cohort(sessions), diagnostic_scope():
            return self._source_owned(claim)

    def _source_owned(self, claim):
        self._notify('claimed', 'source', claim.job.id, claim.token)
        event=None
        try:
            event = self.queue.get_event(claim.job.event_id)
            from .thought_source_policy import event_eligibility
            eligibility = event_eligibility(event)
            if not eligibility['allowed']:
                with self.queue.store.transaction(write=True) as c:
                    self.queue._assert_owned(c, claim)
                    c.execute("UPDATE memory_capture_jobs SET status='completed',phase='excluded',error=?,lease_token=NULL,lease_until=NULL WHERE id=?",
                        (eligibility['policy'] + ': ' + eligibility['reason'], claim.job.id))
                return self.queue.get(claim.job.id)
            resumed = claim.job.phase == 'partial_source'
            context = [] if resumed or self.claim_bound_source_extractor_factory is not None else self._context(event)
            with self._processing(('source-v1', event.id, [row.id for row in context]),
                lambda c: self.queue._assert_owned(c, claim), lambda: self.queue.renew_claim(claim),
                self.queue._refresh_generation, lambda key, body: self.queue._save_refresh_generation(claim, key, body)) as replay:
                self._process_source_claim(claim, event, context, replay, resumed=resumed)
            return self.queue.get(claim.job.id)
        except LeaseLost as error:
            if getattr(self,'capture_batch_id',None) and event and event.id in getattr(self,'_capture_checked_event_ids',()):
                from .batch_failure_reason import tag_publication_drift
                tag_publication_drift(error,'lease_changed')
                raise
            return self.queue.get(claim.job.id)
        except Exception as error:
            if getattr(self,'capture_batch_id',None):
                from .batch_failure_reason import publication_drift
                if publication_drift(error) is not None:
                    raise
            try:
                return self.queue._fail(claim, ProtectedContextError() if restricted() else error,
                    retry_without_limit=self.claim_bound_source_extractor_factory is not None)
            except LeaseLost:
                return self.queue.get(claim.job.id)
        finally:
            self._notify('released', 'source', claim.job.id, claim.token)

    @contextmanager
    def _source_extractor(self, event, claim):
        bind = self.claim_bound_source_extractor_factory
        if bind is None:
            yield self.source_extractor_factory(self.engine)
            return
        if claim.job.event_id != event.id:
            raise LeaseLost('source extraction request does not belong to this claim')
        lease = _SourceAttemptLease(self.queue, claim)
        try:
            lease.ensure_active()
            request = SourceExtractionRequest(event.id, event.scope, event.session_id,
                                              canonical_session_id(event), lease)
            yield bind(self.engine, request)
            lease.ensure_active()
        finally:
            lease.close()

    def _prepare_source_assertions(self, event, drafts):
        # A provider-free fixture retains the existing source path.
        return None

    def _process_source_claim(self, claim, event, context, replay, *, resumed, _checked_create=None):
        from .thought_engine import SourceDraftRepairPending
        carried, prepared, changed, pending = [], [], [], None
        assertions = None
        repeat_slot=None
        update_slot=None
        recovered_creates=()
        checked_window=event.id in getattr(self,'_capture_checked_event_ids',())
        if checked_window:
            if resumed or _checked_create is not None:
                raise ValueError('checked window must own its initial slot')
            from .native_assertion_check import _CreateApproval,_ContextCreateApproval,_WindowRepeatSlot,_UpdateApproval
            slots=self._capture_assertion_plans[event.id]
            expected=getattr(self,'_capture_recovered_create_counts',{}).get(event.id)
            if expected is not None:
                if len(slots)!=expected or len(slots)<2 or any(type(slot) is not _CreateApproval for slot in slots):
                    raise ValueError('recovered checked source group changed')
                recovered_creates=slots
            elif len(slots)>1:
                raise ValueError('checked window requires a single source slot')
            if slots and not recovered_creates:
                slot=slots[0]
                if type(slot) in (_CreateApproval,_ContextCreateApproval):
                    _checked_create=slot
                elif type(slot) is _UpdateApproval:
                    update_slot=slot
                elif type(slot) is _WindowRepeatSlot:
                    repeat_slot=slot
                else:
                    raise ValueError('invalid checked window slot')
            assertions=tuple(item.plan for item in slots)
        try:
            if checked_window:
                pass
            elif _checked_create is not None:
                from .native_assertion_check import _CreateApproval
                if type(_checked_create) is not _CreateApproval or resumed:
                    raise ValueError('sealed create requires one initial source slot')
                assertions = (_checked_create.plan,)
            elif resumed:
                context, carried, feedback = self._load_source_draft_checkpoint(claim)
                with self._source_extractor(event, claim) as extractor:
                    prepared = extractor.resume(event, context, carried, feedback)
            else:
                _, event_id, origin, _, _ = self.engine._source_packet(event)
                changed = self.engine.reusable_source_thoughts(event_id, origin)
                if not changed:
                    with self._source_extractor(event, claim) as extractor:
                        drafts = extractor.extract(event, context)
                    assertions = self._prepare_source_assertions(event, drafts)
                    # The shared path commits with the source receipt below.
                    if assertions is None and self.claim_bound_source_extractor_factory is not None:
                        preflight=getattr(extractor,'publication_preflight',None)
                        if preflight is not None:preflight()
                        check=getattr(extractor,'publication_check',None)
                        def final_check(db):
                            self.queue._assert_owned(db,claim)
                            if check is not None:check(db)
                        with publication_guard(final_check):
                            changed=self.engine._publish(drafts,origin=origin,rebuild=False)
                    elif assertions is None:
                        changed=self.engine._publish(drafts,origin=origin)
        except SourceDraftRepairPending as failure:
            if restricted():
                raise ProtectedContextError() from None
            pending = failure
            prepared = failure.accepted
        if assertions is None and prepared:
            seen = {(row.text, row.question) for row in carried}
            distinct = []
            for draft, bases in prepared:
                key = (draft['text'], draft['question'])
                if key not in seen:
                    seen.add(key)
                    distinct.append((draft, bases))
            assertions = self._prepare_source_assertions(event, distinct)
        with self.queue.store.transaction(write=True) as c:
            self.queue._assert_owned(c, claim)
            if _checked_create is not None:
                _checked_create.assert_worker_slot(c,self.queue,claim,event)
                if self.engine.reusable_source_thoughts(event.id,_checked_create.plan.origin):
                    raise ThoughtConflict('source already has an accepted publication')
            if recovered_creates:
                origin=recovered_creates[0].plan.origin
                if self.engine.reusable_source_thoughts(event.id,origin):
                    raise ThoughtConflict('recovered source already has an accepted publication')
                for entry in recovered_creates:
                    entry.assert_worker_slot(c,self.queue,claim,event)
                    if entry.plan.origin!=origin:
                        raise ThoughtConflict('recovered source origin changed across checked drafts')
            if update_slot is not None:
                update_slot.assert_worker_slot(c,self.queue,claim,event)
            if any(self.engine.thoughts.get(row.id) != row for row in carried):
                raise RuntimeError('An accepted source thought changed during its residual review')
            if assertions is None:
                extra = self.engine.publish_source_drafts(event, prepared, covered=carried) if prepared else []
                changed.extend(extra)
                work = changed
            else:
                extra, work, affected = [], [], []

                def on_publish(previous, published):
                    if previous is None:
                        if (published.origin.get('kind') == 'source_interpretation'
                                and published.origin.get('event_id') == event.id):
                            work.append(published)
                    elif previous.id == published.id and not same_meaning_version(previous, published):
                        affected.append(published)

                def guard(db):
                    check_processing_cancelled()
                    self.queue._assert_owned(db, claim)

                # Record actual inserts/new versions only. A reuse adds provenance
                # without opening a new divider pass or dependency cascade.
                with publication_guard(guard, on_publish=on_publish):
                    for plan in assertions:
                        guard(c)
                        if repeat_slot is not None:
                            from .native_assertion_check import _lease_identity
                            if (repeat_slot.approval._queue is not self.queue
                                    or repeat_slot.approval._claim_identity!=_lease_identity(claim)):
                                raise LeaseLost('checked repeat slot changed source lease')
                            changed.append(plan.commit(_repeat_approval=repeat_slot.approval))
                        else:
                            from contextlib import nullcontext
                            prospective=getattr(self,'_prospective_capture',None)
                            verify=prospective.writer(event.id,plan) if prospective is not None else nullcontext()
                            with verify:
                                changed.append(plan.commit())
                if affected:
                    self.enqueue_dependents(affected)
            accepted = {row.id: row for row in [*carried, *changed]}
            ids = list(accepted)
            if _checked_create is not None and len(ids)!=1:
                raise ThoughtConflict('sealed create must complete exactly one source slot')
            if recovered_creates and (len(ids)!=len(recovered_creates) or any(
                    row.version!=1 or row.origin!=recovered_creates[0].plan.origin for row in accepted.values())):
                raise ThoughtConflict('recovered source group did not publish exactly its checked new thoughts')
            observations=getattr(self,'_capture_advisory',{}).get(event.id,())
            if observations:
                from .source_review_observations import record
                for observation in observations:
                    saved=record(c,event,observation,self.queue._time())
                    self.engine._emit('source_review_disagreement',event_id=event.id,
                                      lane=saved['lane'],reasons=saved['reasons'])
            self.enqueue_changed(work)
            if pending is not None:
                progress = {'context_ids': [row.id for row in context], 'feedback': pending.feedback,
                            'accepted': [self.engine._basis(row) for row in accepted.values()]}
                from .frozen_retry import preserve_frozen_partial
                progress = preserve_frozen_partial(c, claim.job.id, progress)
                c.execute('INSERT INTO memory_source_draft_checkpoints(job_id,progress) VALUES (?,?) '
                          'ON CONFLICT(job_id) DO UPDATE SET progress=excluded.progress',
                          (claim.job.id, json.dumps(progress)))
                c.execute("UPDATE memory_capture_jobs SET phase='partial_source',extracted_ids=? WHERE id=?",
                          (json.dumps(ids), claim.job.id))
                self.queue._fail(claim, pending,
                    retry_without_limit=self.claim_bound_source_extractor_factory is not None)
            else:
                replay.confirm()
                from .frozen_retry import close_frozen_dispatch
                preserve_dispatch = close_frozen_dispatch(c, claim.job.id)
                c.execute("UPDATE memory_capture_jobs SET status='completed',phase='done',error=NULL,"
                    'lease_token=NULL,lease_until=NULL,extracted_ids=?,updated_at=?,available_at=? WHERE id=?',
                    (json.dumps(ids), self.queue._time(), self.queue._time(), claim.job.id))
                replay.clear(c,'memory_refresh_generations')
                if resumed and not preserve_dispatch:
                    c.execute('DELETE FROM memory_source_draft_checkpoints WHERE job_id=?', (claim.job.id,))
        for row in extra:
            self.engine._emit('publication', thought=self.engine._basis(row), bases=row.bases)

    def _load_source_draft_checkpoint(self, claim):
        with self.queue.store.transaction() as c:
            saved = c.execute('SELECT progress FROM memory_source_draft_checkpoints WHERE job_id=?',
                              (claim.job.id,)).fetchone()
        if saved is None:
            raise RuntimeError('Pending source draft repair has no durable checkpoint')
        checkpoint = json.loads(saved[0])
        if [ref['thought_id'] for ref in checkpoint['accepted']] != claim.job.extracted_ids:
            raise RuntimeError('Pending source draft repair lost its accepted thought references')
        context = [self.queue.get_event(event_id) for event_id in checkpoint['context_ids']]
        carried = [self.engine.thoughts.get(thought_id) for thought_id in claim.job.extracted_ids]
        if any(row is None for row in context) or any(
                row is None or row.version != ref['version'] or row.origin.get('event_id') != claim.job.event_id
                for row, ref in zip(carried, checkpoint['accepted'])):
            raise RuntimeError('A pinned source draft repair basis or accepted thought changed')
        return context, carried, checkpoint['feedback']

    def enqueue_changed(self, changed):
        changed = list(changed)
        self.work.enqueue(changed)

    def enqueue_dependents(self, changed, *, retired=False):
        for child in changed:
            cause = (child.id, child.version, 'retired') if retired else (child.id, child.version)
            after_id = ''
            while True:
                parents = self.engine.thoughts.direct_dependents(child.id, limit=100, after_id=after_id)
                for parent in parents:
                    if parent.id != child.id and can_refresh(self.engine, parent) and any(
                            basis.get('thought_id') == child.id and self._basis_changed(basis, child, retired)
                            for basis in parent.bases):
                        self.work.enqueue_refresh(parent, cause)
                if len(parents) < 100:
                    break
                after_id = parents[-1].id

    def _basis_changed(self, basis, child, retired=False):
        if retired:
            return True
        if basis['version'] == child.version:
            return False
        previous = self.engine.thoughts.get(child.id, basis['version'])
        return not same_meaning_version(previous, child)

    def _refresh_owner_correction(self, task, current, cause):
        from .correction_refresh_commit import (completed_direct_refresh,independent_material,
                                                  persist_checked_direct_refresh)
        from .correction_refresh_evidence import catalog_material, catalog_reader, materialize_text_correction
        from .thought_corrections import select
        entitlement=self.owner_correction_entitlement
        if entitlement is None or (entitlement.lane,entitlement.canonical_scope)!=tuple(cause[-2:]):
            raise ThoughtConflict('Owner correction refresh is not admitted in this worker')
        thoughts=self.engine.thoughts
        admission=dict(lane=entitlement.lane,scope=entitlement.canonical_scope)
        with self.queue.store.transaction() as db:
            self.work.owned(db,task)
            from .correction_entitlement import source_card_provenance
            provenance=source_card_provenance(db,thought_id=cause[1],expected_version=cause[2])
            cohort=task.get('processing_session_ids')
            if (provenance.scope!=entitlement.canonical_scope or len(provenance.sessions)!=1
                    or len(provenance.session_bases)!=1
                    or cohort is not None and not provenance.sessions.issubset(cohort)):
                raise ThoughtConflict('Owner correction provenance is outside the admitted worker session')
            replay=completed_direct_refresh(thoughts,db,cause,current.id)
            corr=select(db,cause[1],cause[2])
            text=corr['material'].get('text') if corr is not None else None
            if type(text) is not str or corr['verified_owner']!=entitlement.owner_sha256:
                raise ThoughtConflict('Current owner correction text is unavailable for this worker')
            packet=materialize_text_correction(thoughts,db,cause,{'start':0,'end':len(text)},**admission)
            if replay is not None:
                return replay
            independent=independent_material(self.engine,db,current,cause)
        def read(pin):
            with self.queue.store.transaction() as db:
                self.work.owned(db,task)
                return catalog_reader(thoughts,db,**admission)(pin)
        record,pin=catalog_material(packet)
        checked=self.engine._prepare([record,*[r for r,_ in independent]],
                                     [pin,*[p for _,p in independent]],question=current.question,
                                     origin=current.origin,read_owner_correction=read)
        if len(checked)!=1:
            raise ThoughtConflict('Owner correction review must yield one checked answer')
        draft,bases=checked[0]
        def guard(db):
            self.work.owned(db,task)
            if self.owner_correction_authority is not None and self.owner_correction_authority()!=entitlement:
                raise ThoughtConflict('Protected correction worker authority changed')
        return persist_checked_direct_refresh(self.engine,current,cause,draft,bases,question=current.question,
                                               guard=guard)

    def _refresh_inputs(self, task, current):
        selected = {}
        needs_refresh = False
        versions = {(basis['thought_id'], basis['version']) for basis in current.bases if 'thought_id' in basis}
        for cause in self.work.causes(task):
            if not isinstance(cause, list) or len(cause) < 3:
                continue
            kind, identity, version = cause[:3]
            if identity == current.id:
                continue
            if kind == 'basis':
                child = self.engine.thoughts.get(identity)
                for key, pinned_version in versions:
                    base_alias = (child is not None and key != identity
                                  and getattr(self.engine.thoughts,'resolve_alias',lambda x:x)(key)==identity)
                    if base_alias or (key == identity and (len(cause) > 3 or
                            (child is not None and pinned_version < version
                             and self._basis_changed({'version':pinned_version}, child)))):
                        needs_refresh = True
            elif kind == 'relevance' and (identity, version) not in versions:
                thought = self.engine.thoughts.get(identity)
                if thought is not None and thought.version == version:
                    selected[identity] = thought
        return needs_refresh or bool(selected), list(selected.values())

    def _refresh_derived(self, current, additional):
        return refresh_thought(self.engine, current, additional=additional)

    def _generalize(self, current, task):
        def on_affected(parents):
            with self.queue.store.transaction(write=True) as connection:
                self.work.owned(connection, task)
                if self.engine.thoughts.get(current.id) != current or any(
                        self.engine.thoughts.get(parent.id) != parent for parent in parents):
                    raise ThoughtConflict('A thought changed during maintenance relevance review')
                self.enqueue_dependents([current])
                for parent in parents:
                    self.work.request(parent, 'refresh', ('relevance', current.id, current.version))
        return self.engine.consolidate([current], on_affected=on_affected)

    def _consolidate(self, task):
        with processing_cohort(task.get('processing_session_ids')):
            return self._consolidate_owned(task)

    def _restage_after_terminal(self,db,identity,completed):
        entitlement=self.owner_correction_entitlement
        if (entitlement is not None and completed['status'] in ('completed','failed')
                and (self.owner_correction_authority is None or self.owner_correction_authority()==entitlement)):
            from .correction_refresh_commit import restage_correction_for_idle_head
            restage_correction_for_idle_head(self.engine.thoughts,db,identity,entitlement=entitlement,
                                             queue_selector=self.processing_session_ids)
        return self.work.get(identity) if entitlement is not None else completed

    def _consolidate_owned(self, task):
        identity, token = task['thought_id'], task['lease_token']
        self._notify('claimed', 'thought', identity, token)
        try:
            current = self.engine.thoughts.get(identity)
            if current is None:
                return self.work.finish(task, task['version'])
            is_refresh = task['action'] == 'refresh'

            def queue_followup(previous, published):
                # A retry can see this head as current before the claim is finished.
                if is_refresh:
                    if previous == current and not same_meaning_version(previous, published):
                        self.enqueue_dependents([published])
                elif previous is None and published.origin.get('kind') == 'inference':
                    self.enqueue_changed([published])

            with self._processing(('change-v2', identity, current.version, task['generation'], task['action']),
                lambda c: self.work.owned(c, task), lambda: self.work.renew(task), self.work.cached,
                lambda key, body: self.work.save(task, key, body), on_publish=queue_followup) as replay:
                processed_version = current.version
                if is_refresh:
                    causes=self.work.causes(task)
                    correction=[c for c in causes if c and c[0]=='owner_correction_text_v1']
                    if correction:
                        if len(causes)!=1:
                            raise ThoughtConflict('Owner correction pilot requires one unmixed cause')
                        result=self._refresh_owner_correction(task,current,correction[0])
                    else:
                        needed, additional = self._refresh_inputs(task, current)
                        result = self._refresh_derived(current, additional) if needed else current
                    if result.id == current.id:
                        processed_version = result.version
                else:
                    self._generalize(current, task)
                replay.confirm()
                with self.queue.store.transaction(write=True) as c:
                    self.work.owned(c, task)
                    replay.clear(c,'memory_thought_generations')
                    completed=self.work.finish(task,processed_version)
                    return self._restage_after_terminal(c,identity,completed)
        except LeaseLost:
            return self.work.get(identity)
        except Exception as error:
            try:
                with self.queue.store.transaction(write=True) as c:
                    failed=self.work.fail(task,error)
                    return self._restage_after_terminal(c,identity,failed)
            except LeaseLost:
                return self.work.get(identity)
        finally:
            self._notify('released', 'thought', identity, token)

    def seconds_until_work(self, *, with_model=True):
        if not with_model and self.engine.gateway is None:
            return None
        with self.queue.store.transaction() as c:
            deadline = processing_deadline(c,self.processing_session_ids,now=self.queue._time(),
                include_pairs=getattr(self,'followup_cycle',None) is not None,
                with_model=with_model or self.engine.gateway is not None,lane=self.lane)
        return max(0.0,(datetime.fromisoformat(deadline)-datetime.fromisoformat(self.queue._time())).total_seconds()) if deadline else None

    def drain(self, limit=100, *, wait_for_retries=False):
        if type(limit) is not int or limit < 0:
            raise ValueError('drain limit must be nonnegative')
        results = []
        while len(results) < limit:
            result = self.run_once()
            if result is not None:
                results.append(result)
                continue
            delay = self.seconds_until_work(with_model=self.engine.model is not None)
            if self.is_paused or not wait_for_retries or delay is None:
                break
            sleep(min(1, max(.05, delay)))
        return results
