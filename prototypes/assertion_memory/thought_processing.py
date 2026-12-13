"""Canonical worker lanes, retaining the existing supervisor's exclusive pause lock."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
import asyncio
import json
import signal
import threading

from .processing_control import paused as processing_paused
from .model import ModelError, ProcessingCancelled, check_processing_cancelled, processing_cancellation
from .diagnostic_privacy import diagnostic_scope
from .processing_pool import ActiveClaims, ProcessingPool
from .storage import MemoryStore, background_write_retry
from .queue import CaptureQueue
from .thought_processing_selection import (canonical_session_id, processing_cohort, source_predicate,
                                            maintenance_predicate, processing_deadline)
from .thought_service import traced_engine
from .thought_trace import ThoughtTrace
from .thought_worker import ThoughtWorker

GROUP_HEARTBEAT_SECONDS = 30


@contextmanager
def _keep_group_claims(queue, active_claims):
    stop = threading.Event()
    interval = min(GROUP_HEARTBEAT_SECONDS, queue._lease_seconds / 3)

    def renew_until_stopped():
        if stop.wait(interval):
            return
        with MemoryStore(queue.store.path) as heartbeat_store, background_write_retry():
            while not stop.is_set():
                if active_claims.snapshot():
                    with heartbeat_store.transaction(write=True) as db:
                        active_claims.renew(db, lease_seconds=queue._lease_seconds)
                stop.wait(interval)

    with ThreadPoolExecutor(max_workers=1) as executor:
        renewal = executor.submit(renew_until_stopped)
        try:
            yield renewal
        finally:
            stop.set()


class _VerifiedCaptureExtractor:
    def __init__(self, prepared):
        self.prepared = prepared

    def extract(self, event, context):
        original, original_context, drafts = self.prepared[event.id]
        if event != original or tuple(context) != original_context:
            raise ModelError('Capture source changed after package verification')
        return drafts

    def resume(self, *_args):
        raise ModelError('A verified capture package is not a repair checkpoint')


class TracedThoughtWorker(ThoughtWorker):
    def __init__(self, *args, capture_cycle=None, followup_cycle=None,
                 followup_config=None, _checked_window_slot_factory=None,
                 _checked_window_eligibility=None, **kwargs):
        self.capture_cycle = capture_cycle
        self.followup_cycle = followup_cycle
        self.followup_config = followup_config
        self._checked_window_slot_factory = _checked_window_slot_factory
        self._checked_window_eligibility = _checked_window_eligibility
        self._capture_checked_event_ids = frozenset()
        super().__init__(*args, **kwargs)
        self.batch_contexts = {}
        self.capture_batch_id = None
        self._verified_capture_ids = frozenset()
        self._capture_assertion_plans = None
        self._capture_advisory = {}
        self._capture_recovered_create_counts = {}

    def _context(self, event):
        if event.id in self.batch_contexts:
            return self.batch_contexts[event.id]
        return super()._context(event)

    @contextmanager
    def _attempt(self, operation, inputs, cancel_claim):
        original = self.engine
        trace = ThoughtTrace(original.store, operation, inputs)
        self.engine = traced_engine(original.thoughts, original.model, original.candidates, trace)
        try:
            yield trace
        except ProcessingCancelled:
            # Releasing the lease and finalizing its trace are one durable outcome.
            with original.store.transaction(write=True) as db:
                cancel_claim(db)
                trace.finish('interrupted')
        except BaseException:
            trace.finish('failed')
            raise
        finally:
            self.engine = original

    def process_source_group(self, event_ids, limit, *, capture_batch_id=None):
        from .thought_worker_queue import track_group_followups
        from .frozen_single_source import source_failure_boundary
        if (len(self.processing_session_ids or ()) != 1 or not 1 <= len(event_ids) <= limit
                or len(set(event_ids)) != len(event_ids)):
            raise ValueError('one source session and a sufficient queue attempt limit are required')
        active_claims = ActiveClaims()
        previous_observer = self.claim_observer

        def observe(event, kind, identity, token):
            active_claims.observe(event, kind, identity, token)
            if previous_observer is not None:
                previous_observer(event, kind, identity, token)

        self.claim_observer = observe
        if capture_batch_id is not None and self.claim_bound_source_extractor_factory is not None:
            raise ValueError('configured claim-bound extractor has no whole-batch construction capability')
        self.capture_batch_id=capture_batch_id
        try:
            with (background_write_retry(), track_group_followups(self) as work,
                  _keep_group_claims(self.queue, active_claims) as renewal):
                if self._run_source_group(event_ids, renewal, active_claims):
                    with source_failure_boundary('group_followup'):
                        self._process_group_followups(work, limit - len(event_ids), renewal)
        except ProcessingCancelled:
            return
        finally:
            self.capture_batch_id=None
            self.claim_observer = previous_observer

    def _run_source_group(self, event_ids, renewal, active_claims):
        from .frozen_single_source import source_failure_boundary
        with source_failure_boundary('group_claim'):
            claims = self._claim_source_group(event_ids)
        for claim in claims:
            active_claims.observe('claimed', 'source', claim.job.id, claim.token)
        error = None
        try:
            if claims:
                self._process_claimed_group(claims, renewal, active_claims)
        except Exception as failure:
            from .model import ModelProviderUnavailable
            if isinstance(failure, ModelProviderUnavailable):
                from .queue import LeaseLost
                for claim in claims:
                    try:
                        self.queue._fail(claim, failure)
                    except LeaseLost:
                        pass
                if self.capture_batch_id is not None:
                    raise
                return False
            error = f'{type(failure).__name__}: {failure}'[:1000]
            raise
        finally:
            with source_failure_boundary('group_cleanup'),self.queue.store.transaction(write=True) as db:
                for claim in claims:
                    self._cancel_source(db, claim, error=error)
        return bool(claims)

    def _claim_source_group(self, event_ids):
        from .thought_processing_selection import pending_sources
        with self.queue.store.transaction(write=True) as c:
            if processing_paused(c) or (self.is_pausing and self.is_pausing()):
                return []
            events = pending_sources(self.queue, self.processing_session_ids[0], event_ids,
                                     capture_batch_id=self.capture_batch_id)
            claims = [self._claim_source(event_id=event.id,capture_batch_id=self.capture_batch_id) for event in events]
            if any(claim is None for claim in claims):
                if self.is_pausing and self.is_pausing():
                    # Roll back any partial admission before returning to the supervisor.
                    raise ProcessingCancelled()
                raise ValueError('a queued source became unavailable during group admission')
            return claims

    def _process_claimed_group(self, claims, renewal, active_claims):
        if self.capture_batch_id is not None:
            self._publish_source_window(claims, renewal, active_claims)
            return
        for claim in claims:
            check_processing_cancelled()
            if renewal.done():
                renewal.result()
            self._source(claim)
            active_claims.observe('released', 'source', claim.job.id, claim.token)

    def _publish_source_window(self, claims, renewal, active_claims):
        if self.capture_cycle is None:
            raise ModelError('Atomic source windows require the ordinary App Server extraction cycle')
        from .frozen_single_source import FrozenSingleSource, source_failure_boundary
        from .batch_attempt_diagnostics import boundary, plan, publication, review_disagreement
        from .native_assertion_check import (checked_source_slot_admission,SourceDraftRevisionRequired,
                                             source_revision_rejection,_RevisionContextFence,_ContextCreateApproval)
        from .batch_failure_reason import SemanticBatchRejection
        from .thought_engine import SourceDraftRepairPending
        from .thought_source_policy import event_eligibility

        with source_failure_boundary('source_context'):
            events = [self.queue.get_event(claim.job.event_id) for claim in claims]
            admitted = [event for event in events if event_eligibility(event)['allowed']]
            prepared = {}
            self.batch_contexts = {event.id:self._context(event) for event in events}

        def check():
            check_processing_cancelled()
            if renewal.done():
                renewal.result()

        def dispatch_guard(_digest):
            check()
            with self.queue.store.transaction(write=True) as db:
                for claim in claims:
                    self.queue._assert_owned(db, claim)

        try:
            # A single package can never cross an admission scope. Legacy
            # receipts retain their individual scope; do not combine them.
            from collections import defaultdict
            windows = defaultdict(list)
            for event in admitted:
                windows[event.scope].append(event)
            slot_numbers={event.id:index for index,event in enumerate(events)}
            plans = {}
            checked_events = set()
            recovered_creates={}
            owners={claim.job.event_id:claim for claim in claims}
            self._prospective_capture=None
            if self.capture_batch_id and self._checked_window_slot_factory is not None:
                from .database_clear import revision
                from .prospective_capture import ProspectiveBatch
                with self.queue.store.transaction() as db:
                    self._prospective_capture=ProspectiveBatch(self.queue,self.engine.thoughts,
                                                               self.capture_batch_id,revision(db))
            for sources in windows.values():
                check()
                first = sources[0]
                with processing_cohort((canonical_session_id(first),)), diagnostic_scope():
                    prospective=self._prospective_capture
                    hints={} if prospective is not None and len(sources)>1 else None
                    def observe(event_id, observation):
                        self._capture_advisory.setdefault(event_id,[]).append(observation)
                        review_disagreement(slot_numbers[event_id],observation[0],observation[3])
                    bound = FrozenSingleSource(self.engine, lambda: self.capture_cycle(first.id)).extract_sources(
                        sources, self.batch_contexts[first.id], arm_dispatch=dispatch_guard,comparison_hints=hints,
                        observe_rejection=observe if self.capture_batch_id else None)
                    if hints is not None:
                        prospective.comparison_hints.update(hints)
                for event in sources:
                    check()
                    context = tuple(self.batch_contexts[event.id])
                    prepared[event.id] = (event, context, bound[event.id])
                    with processing_cohort((canonical_session_id(event),)),source_failure_boundary('assertion_plan'):
                        drafts=bound[event.id]
                        if (self._checked_window_slot_factory is None
                                or (drafts and self._checked_window_eligibility is not None
                                    and not self._checked_window_eligibility(event,drafts))):
                            # Select the existing independently verified path before any
                            # checked Main call. Never fall back after a checked rejection.
                            admission=('checked_disabled' if self._checked_window_slot_factory is None
                                       else checked_source_slot_admission(event,drafts))
                            plan(slot_numbers[event.id],'ordinary',admission)
                            plans[event.id] = self._prepare_source_assertions(event,drafts)
                            prospective=self._prospective_capture
                            if prospective is not None:
                                future=any(bound[raw.id] and (self._checked_window_eligibility is None
                                           or self._checked_window_eligibility(raw,bound[raw.id]))
                                           for raw in sources[sources.index(event)+1:])
                                prospective.stage(event,owners[event.id],plans[event.id],needed=future)
                        else:
                            checked_events.add(event.id)
                            if not drafts:
                                plan(slot_numbers[event.id],'empty','no_drafts')
                                plans[event.id]=()
                                continue
                            from .native_assertion_check import checked_window_slot,_UpdateApproval
                            plan(slot_numbers[event.id],'native_checked','checked')
                            rejected_drafts=drafts
                            try:
                                try:
                                    slot=self._checked_window_slot_factory(self,event,drafts,owners[event.id])
                                except SourceDraftRevisionRequired as issue:
                                    # Re-enter normal source verification on exactly this member.
                                    # Never publish the rejected draft, drop it, or use an ordinary
                                    # path that avoids a fresh checked Main/Checker decision.
                                    old=drafts[0][0]
                                    with diagnostic_scope():
                                        regenerated=FrozenSingleSource(self.engine,lambda:self.capture_cycle(event.id)).extract_sources(
                                            (event,),self.batch_contexts[first.id],arm_dispatch=dispatch_guard,
                                            revision_window=sources,source_revision={
                                                'previous':{k:old[k] for k in ('text','question','event_time') if k in old},
                                                'checker':issue.feedback})
                                    revised=regenerated[event.id]
                                    original_earlier={raw.id:raw for raw in sources[:sources.index(event)]}
                                    eligible={raw.id:raw for raw in context
                                              if raw.id in original_earlier and raw==original_earlier[raw.id]}
                                    rejection=source_revision_rejection(event,revised[:1],old,context_ids=eligible,
                                        previous_bases=drafts[0][1],review_reason=issue.feedback['reason'])
                                    if rejection is not None:
                                        boundary(rejection)
                                        raise SemanticBatchRejection([issue.feedback['reason']])
                                    if len(revised)>1:
                                        from .native_assertion_check import _CreateApproval,supports_native_checked_source_slot
                                        from .batch_attempt_diagnostics import boundary,recovered_child_check
                                        # The existing prospective cache has one owner/version per
                                        # source. Do not silently hide a required same-batch preview.
                                        if (any(not supports_native_checked_source_slot(event,[pair]) for pair in revised)
                                                or prospective is not None and any(
                                                    type(hint) is tuple and hint[1][0]==event.id
                                                    for hint in prospective.comparison_hints.values())):
                                            boundary('source_revision_group_admission')
                                            raise SemanticBatchRejection([issue.feedback['reason']])
                                        was_repaired=False
                                        while True:
                                            result=[]
                                            try:
                                                for index,pair in enumerate(revised):
                                                    check()
                                                    entry=self._checked_window_slot_factory(self,event,[pair],owners[event.id])
                                                    if type(entry) is not _CreateApproval:
                                                        boundary('source_revision_group_admission')
                                                        raise SemanticBatchRejection([issue.feedback['reason']])
                                                    result.append(checked_window_slot(entry,[pair],owners))
                                                    recovered_child_check(int(was_repaired),index,'yes',basis_count=len(pair[1]))
                                            except SourceDraftRevisionRequired as repeated:
                                                recovered_child_check(int(was_repaired),index,'no',
                                                    reason=repeated.feedback['reason'],basis_count=len(pair[1]))
                                                if was_repaired:
                                                    rejected_drafts=[pair]
                                                    raise SemanticBatchRejection([repeated.feedback['reason']]) from None
                                                was_repaired=True
                                                # Discard all prior child approvals: native recheck
                                                # must bind every member of the replacement group.
                                                with diagnostic_scope(),source_failure_boundary('source_review'):
                                                    revised=FrozenSingleSource(self.engine,lambda:self.capture_cycle(event.id)).revise_recovered_group(
                                                        event,revised,index,repeated.feedback,arm_dispatch=dispatch_guard)
                                                if len(revised)<2 or any(not supports_native_checked_source_slot(event,[p]) for p in revised):
                                                    boundary('source_revision_group_admission')
                                                    raise SemanticBatchRejection([repeated.feedback['reason']])
                                                continue
                                            break
                                        plans[event.id]=tuple(result)
                                        recovered_creates[event.id]=len(result)
                                        prepared[event.id]=(event,context,revised)
                                        continue
                                    used={b['event_id'] for b in revised[0][1]}-{event.id}
                                    extra={}
                                    if used:
                                        from .database_clear import revision
                                        with self.queue.store.transaction() as db:
                                            fence=_RevisionContextFence(self.queue,self.capture_batch_id,revision(db),
                                                event,owners[event.id],
                                                tuple((raw,owners[raw.id]) for raw in sources if raw.id in used)).seal(db)
                                        extra['_context_fence']=fence
                                    check()
                                    try:
                                        slot=self._checked_window_slot_factory(self,event,revised,owners[event.id],**extra)
                                    except SourceDraftRevisionRequired as repeated:
                                        rejected_drafts=revised
                                        raise SemanticBatchRejection([repeated.feedback['reason']]) from None
                                    drafts=revised
                                    prepared[event.id]=(event,context,drafts)
                            except (SemanticBatchRejection,SourceDraftRepairPending) as rejected:
                                reasons=(rejected.reasons if isinstance(rejected,SemanticBatchRejection)
                                         else tuple(ref['reason'] for ref in rejected.feedback))
                                self._capture_advisory.setdefault(event.id,[]).extend(
                                    ('native_checked',draft,bases,reasons) for draft,bases in rejected_drafts)
                                # No verified slot was approved. Leave the original draft out
                                # of re-use, prospective heads and dependency publication.
                                review_disagreement(slot_numbers[event.id],'native_checked',reasons)
                                plans[event.id]=()
                                continue
                            if type(slot) is _UpdateApproval:
                                revised, frozen, _ = slot.plan.research.assertion
                                if (len(drafts)!=1 or tuple(drafts[0][1])!=tuple(frozen)
                                        or drafts[0][0].get('question')!=revised.get('question')):
                                    raise ModelError('reviewed update changed its source or identity slot')
                                drafts=[(revised,frozen)]
                                prepared[event.id]=(event,context,drafts)
                            plans[event.id]=(checked_window_slot(slot,drafts,owners),)
                            prospective=self._prospective_capture
                            if prospective is not None:
                                future=any(bound[raw.id] and (self._checked_window_eligibility is None
                                           or self._checked_window_eligibility(raw,bound[raw.id]))
                                           for raw in sources[sources.index(event)+1:])
                                prospective.stage_checked(event,owners[event.id],slot,needed=future)

            self._capture_checked_event_ids = frozenset(checked_events)
            self._capture_assertion_plans = plans
            self._capture_recovered_create_counts = recovered_creates
            previous = self.source_extractor_factory
            self.source_extractor_factory = lambda _engine: _VerifiedCaptureExtractor(prepared)
            self._verified_capture_ids = frozenset(prepared)
            try:
                publication()
                with source_failure_boundary('atomic_publish'),self.queue.store.transaction(write=True) as db:
                    self.queue._scheduler_schema(db)
                    prospective=self._prospective_capture
                    if prospective is not None:
                        checked=(slot for event_id in sorted(checked_events,key=slot_numbers.__getitem__)
                                 for slot in plans[event_id])
                        prospective.prewrite(db,checked,claims)
                    # All supplemental source leases still exist at this preflight.
                    # The same atomic transaction may complete them before their target.
                    for checked_event_id in sorted(checked_events,key=slot_numbers.__getitem__):
                        for slot in plans[checked_event_id]:
                            if type(slot) is _ContextCreateApproval:
                                slot.fence.assert_batch(db,active=True)
                    for claim in claims:
                        check()
                        publication(slot_numbers[claim.job.event_id])
                        self._source(claim)
                        if prospective is not None:
                            prospective.assert_published(claim.job.event_id)
                        if self.queue.get(claim.job.id).status != 'completed':
                            raise ModelError('Capture window cannot publish atomically')
                        active_claims.observe('released','source',claim.job.id,claim.token)
            finally:
                self.source_extractor_factory = previous
        finally:
            self.batch_contexts = {}
            self._verified_capture_ids = frozenset()
            self._capture_checked_event_ids = frozenset()
            self._capture_assertion_plans = None
            self._capture_advisory = {}
            self._capture_recovered_create_counts = {}
            self._prospective_capture=None

    def _process_group_followups(self, work, limit, renewal):
        for _ in range(limit):
            check_processing_cancelled()
            if renewal.done():
                renewal.result()
            task = work.claim_next(self.is_pausing)
            if task is None:
                break
            self._consolidate(task)

    def _prepare_source_assertions(self, event, drafts):
        if self._capture_assertion_plans is not None:
            return self._capture_assertion_plans[event.id]
        if self.capture_cycle is None:
            return None
        if self.queue.store._writing:
            raise RuntimeError('Assertion preparation must not run inside a write transaction')
        from .capture_question_research import prepare_assertion
        plans = []
        for pair in drafts:
            check_processing_cancelled()
            plans.append(prepare_assertion(self.engine, event, pair, lambda: self.capture_cycle(event.id),
                                           context_limit=self.context_limit))
        return plans

    @contextmanager
    def _source_extractor(self, event, claim):
        if self.capture_cycle is None or event.id in self._verified_capture_ids:
            with super()._source_extractor(event, claim) as extractor:
                yield extractor
            return
        from .frozen_single_source import FrozenSingleSource

        from .frozen_retry import arm_frozen_dispatch

        def arm_dispatch(digest):
            with self.queue.store.transaction(write=True) as db:
                self.queue._assert_owned(db, claim)
                self.queue._scheduler_schema(db)
                arm_frozen_dispatch(db, claim.job.id, claim.job.phase, digest)

        class ClaimedSource(FrozenSingleSource):
            def extract(adapter, event, context):
                def observe(event_id, observation):
                    self._capture_advisory.setdefault(event_id,[]).append(observation)
                return adapter.extract_sources((event,),context,arm_dispatch=arm_dispatch,
                                               observe_rejection=observe)[event.id]

        yield ClaimedSource(self.engine, lambda: self.capture_cycle(event.id))

    def _source(self, claim):
        with self._attempt('source', {'event_id': claim.job.event_id, 'job_id': claim.job.id,
                           'attempt':claim.job.attempts,'previous_error':(
                               'Prior claim-bound source error details redacted'
                               if self.claim_bound_source_extractor_factory is not None and claim.job.error
                               else claim.job.error)},
                           lambda db: self._cancel_source(db, claim)) as trace:
            check_processing_cancelled()
            try:
                result = super()._source(claim)
                trace.finish('completed' if result.status == 'completed' else 'retry_required')
                return result
            finally:
                if self.capture_batch_id is None:
                    self._capture_advisory.pop(claim.job.event_id,None)

    def _next_pair_review(self):
        if self.followup_cycle is None:
            return None
        from .processing_duplicates import PairReviewQueue, process_pair
        queue=PairReviewQueue(self.engine.store)
        claim=queue.claim(is_pausing=self.is_pausing,session_ids=self.processing_session_ids)
        if claim is None:
            return None
        return process_pair(self.engine,queue,claim,lambda:self.followup_cycle(claim['id']))

    def _refresh_derived(self, current, additional):
        if self.followup_cycle is None:
            return super()._refresh_derived(current, additional)
        from .processing_refresh import refresh_in_common_processing
        return refresh_in_common_processing(self.engine, current,
            lambda: self.followup_cycle(current.id), additional=additional)

    def _generalize(self, current, task):
        if self.followup_cycle is None or current.origin.get('kind') != 'source_interpretation':
            return super()._generalize(current, task)
        from .query_jobs import submit_published_thought_questions
        from .thought_store import ThoughtConflict

        event_id = current.origin.get('event_id')
        event = self.queue.get_event(event_id) if event_id is not None else None
        if (event is None or not any(basis.get('event_id') == event.id for basis in current.bases)
                or current.origin.get('session_id') != event.session_id):
            raise ModelError('Reviewed follow-up requires its admitted source event')

        def before_enqueue(db):
            check_processing_cancelled()
            self.work.owned(db, task)
            head = db.execute('SELECT current_version FROM memory_thoughts WHERE id=?',
                              (current.id,)).fetchone()
            if head is None or head[0] != current.version:
                raise ThoughtConflict('Published thought changed while questions were reviewed')

        with self.queue.store.transaction() as db:
            before_enqueue(db)
        result = asyncio.run(submit_published_thought_questions(
            self.followup_config, current, event, self.followup_cycle, before_enqueue))
        with self.queue.store.transaction(write=True) as db:
            self.work.owned(db, task)
            self.enqueue_dependents([current])
        return result

    def _consolidate(self, task):
        with self._attempt(task.get('action','consolidate'), {'thought_id': task['thought_id'],
                           'version': task['version'], 'generation': task.get('generation'),
                           'attempt':task.get('attempts'),'previous_error':task.get('error')},
                           lambda db: self._cancel_thought(db, task)) as trace:
            check_processing_cancelled()
            result = super()._consolidate(task)
            trace.finish('completed' if result['status'] == 'completed' else 'retry_required')
            return result


    def _cancel_source(self, db, claim, *, error=None):
        now = self.queue._time()
        db.execute("UPDATE memory_capture_jobs SET status='pending',attempts=max(0,attempts-1),"
                   "lease_token=NULL,lease_until=NULL,available_at=?,updated_at=?,error=coalesce(?,error) "
                   "WHERE id=? AND status='running' AND lease_token=?",
                   (now, now, error, claim.job.id, claim.token))

    def _cancel_thought(self, db, task):
        db.execute("UPDATE memory_thought_work SET status='pending',attempts=max(0,attempts-1),"
                   "lease_token=NULL,lease_until=NULL,available_at=? "
                   "WHERE thought_id=? AND status='running' AND lease_token=?",
                   (self.queue._time(), task['thought_id'], task['lease_token']))


def _recover_selected(queue, session_ids):
    """The caller owns the same exclusive worker lock as ordinary processing."""
    now=queue._time()
    with queue.store.transaction(write=True) as db:
        from .thought_processing_selection import source_claim_predicate
        predicate,arguments=source_claim_predicate(db,session_ids)
        db.execute("UPDATE memory_capture_jobs AS j SET status='pending',lease_token=NULL,lease_until=NULL,"
            "available_at=?,updated_at=? WHERE status='running' AND event_id IN "
            f"(SELECT e.id FROM memory_raw_events e WHERE json_extract(e.metadata,'$.capture_batch_id') IS NULL AND {predicate})",
            (now,now,*arguments))
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_thought_work'").fetchone()
        if session_ids is not None and exists:
            predicate,arguments=maintenance_predicate(db,session_ids,'w')
            db.execute("UPDATE memory_thought_work SET status='pending',lease_token=NULL,lease_until=NULL,"
                "available_at=? WHERE status='running' AND thought_id IN "
                f'(SELECT w.thought_id FROM memory_thought_work w WHERE {predicate})',(now,*arguments))


def _deadline(store, config, *, include_batches=True):
    with store.transaction() as db:
        from .mcp_server import _processing_selector
        return processing_deadline(db,_processing_selector(config,db),
            now=datetime.now(timezone.utc).isoformat(timespec='microseconds'),
            with_model=config.provider!='none',include_batches=include_batches,
            include_pairs=bool(config.capture_app_server_roles))


@contextmanager
def _worker_signals():
    """SIGINT/SIGTERM drain; SIGUSR1 also cancels outstanding model calls."""
    pausing = False
    cancelling = False

    def request_pause(signum, frame):
        nonlocal pausing, cancelling
        pausing = True
        if signum == signal.SIGUSR1:
            cancelling = True

    previous = {}
    try:
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGUSR1):
                previous[signum] = signal.signal(signum, request_pause)
        yield (lambda: pausing), (lambda: cancelling)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def run_pool(config, lock, idle_handoff, *, limit=0):
    """Called only after the MCP supervisor acquired db+'.worker.lock'."""
    with _worker_signals() as (is_pausing, is_cancelling):
        from .queue_session_control import worker_selection_changed
        from .processing_control import read_from_path
        owner_pause_seen = threading.Event()

        def stop_claiming():
            if owner_pause_seen.is_set() or is_pausing() or worker_selection_changed(config):
                return True
            if read_from_path(config.db)[0]:
                # A paused epoch never resumes in place. Its admitted work
                # drains while the supervisor still owns the worker lease.
                owner_pause_seen.set()
                return True
            return False

        if not stop_claiming():
            return _run_pool(config, lock, idle_handoff, limit, stop_claiming, is_cancelling)


def _run_pool(config, lock, idle_handoff, limit, is_pausing, is_cancelling):
    from .mcp_server import _processing_selector
    capture_cycle = None
    if config.capture_app_server_roles:
        from .capture_app_server_entry import configured_capture_cycle
        capture_cycle = configured_capture_cycle(config)
    claims = ActiveClaims()
    with MemoryStore(config.db) as store:
        with store.transaction() as db:
            selector = _processing_selector(config,db)
        if selector == () and limit:
            return
        queue=CaptureQueue(store)
        if config.source_event_ids is not None:
            if not is_pausing():
                with processing_cancellation(is_cancelling):
                    current = config.service(store)
                    worker = TracedThoughtWorker(current.queue, current.engine, lock_owned=True,
                                                 processing_session_ids=config.processing_session_ids,
                                                 is_pausing=is_pausing, capture_cycle=capture_cycle,
                                                 context_limit=config.conversation_context_limit)
                    worker.process_source_group(config.source_event_ids, limit)
            return
        if selector != ():
            from .fresh_processing import ensure_selector
            with store.transaction() as db:
                recover = not config.auto_process_fresh_mac or ensure_selector(db)
            if recover:
                _recover_selected(queue,selector)
        if not limit:
            from .capture_batch import fence_interrupted
            with store.transaction(write=True) as db:
                fence_interrupted(db)

        @contextmanager
        def factory(lane, observer):
            with MemoryStore(config.db) as local, processing_cancellation(is_cancelling):
                current = config.service(local)
                from .queue_pause_binding import runtime_correction_authority
                correction_grant=(lambda:runtime_correction_authority(config)) if lane=='maintenance' else None
                yield TracedThoughtWorker(current.queue, current.engine, lane=lane,
                                          lock_owned=True, claim_observer=observer,
                                          processing_session_ids=selector,
                                          is_pausing=is_pausing,
                                          capture_cycle=capture_cycle if lane == 'source' else None,
                                          followup_cycle=capture_cycle if lane == 'maintenance' else None,
                                          followup_config=config,
                                          owner_correction_entitlement=correction_grant() if correction_grant else None,
                                          owner_correction_authority=correction_grant,
                                          context_limit=config.conversation_context_limit)

        def heartbeat():
            if claims.snapshot():
                with store.transaction(write=True) as db:
                    claims.renew(db)

        from .queue_parallelism import processing_capacity

        # Native batch phase uses the source limit, without interleaving ordinary
        # source publication from another path. It shares the supervisor's flock.
        if not limit:
            from .capture_batch import pending_dispatchable, run_next

            def native_ready(local):
                with local.transaction() as db:
                    return not processing_paused(db) and pending_dispatchable(db) is not None

            @contextmanager
            def batch_factory(_lane, _observer):
                with MemoryStore(config.db) as local, processing_cancellation(is_cancelling):
                    class BatchWorker:
                        model=True

                        def run_once(self):
                            if not native_ready(local):
                                return None
                            return True if run_next(config,local,is_pausing,capture_cycle=capture_cycle) else None

                        def seconds_until_work(self, *, with_model):
                            return 0 if native_ready(local) else None
                    yield BatchWorker()

        completed = 0
        while not is_pausing():
            with store.transaction() as db:
                selector=_processing_selector(config,db)
            if not limit and native_ready(store):
                batch_capacity=processing_capacity(config)
                batch_capacity['maintenance_workers']=None
                pool=ProcessingPool(batch_factory,idle_seconds=config.worker_idle_seconds,
                                    is_pausing=is_pausing,**batch_capacity)
                pool.run()
                continue
            if selector == ():
                if idle_handoff(lock, lambda: _deadline(store,config)):
                    return
                continue
            remaining = limit-completed if limit else 0
            capacity = processing_capacity(config)
            pool = ProcessingPool(factory, limit=remaining,
                idle_seconds=min(config.worker_idle_seconds,1.0) if config.auto_process_fresh_mac else config.worker_idle_seconds,
                claims=claims, heartbeat=heartbeat, is_pausing=is_pausing, **capacity)
            completed += pool.run()['completed']
            if is_pausing() or (limit and completed >= limit):
                return
            if idle_handoff(lock, lambda: _deadline(store,config,include_batches=not limit)):
                return


