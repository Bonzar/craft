"""Optional ordinary-capture adapter; no provider, flags, or live wiring here."""
from contextlib import contextmanager
from copy import deepcopy
from . import query_timing as timing
from .frozen_source_envelope import FrozenObjection, FrozenSourceEnvelope
from .model import ModelError
from .event_time import bind as bind_event_time
from .thought_engine import SourceDraftRepairPending, empty_material
from .thought_engine_contract import thought_drafts
from .thought_support import prepare_support

# Adapter consumes only objections already classified by a trusted verifier.
REASONS=frozenset({'unsupported_claim','missing_meaning','scope_mismatch'})


# Runtime-owned stage labels only. Never classify by parsing exception text.
_SOURCE_BATCH_PHASES = frozenset({
    'source_prepare', 'provider_construct', 'draft_validation', 'coverage_review',
    'source_review', 'result_binding', 'assertion_plan', 'atomic_publish',
    'worker_setup', 'group_dispatch', 'group_claim', 'source_context',
    'group_cleanup', 'group_followup', 'terminal_read',
})


def source_batch_failure_phase(error):
    value = getattr(error, '_source_batch_failure_phase', None)
    return value if isinstance(error, ModelError) and type(value) is str and value in _SOURCE_BATCH_PHASES else None


@contextmanager
def source_failure_boundary(phase):
    try:
        yield
    except ModelError as error:
        if source_batch_failure_phase(error) is None:
            error._source_batch_failure_phase = phase
        raise


def _at_source_phase(phase, call, *args, **kwargs):
    with source_failure_boundary(phase):
        return call(*args, **kwargs)


class FrozenSingleSource:
    def __init__(self, engine, admitted_cycle):
        self.engine=engine
        self.admitted_cycle=admitted_cycle

    def extract(self,event,context,*,arm_dispatch):
        result = self.extract_sources((event,), context, arm_dispatch=arm_dispatch)
        return result[event.id]

    def extract_sources(self, events, context, *, arm_dispatch, source_revision=None, revision_window=None):
        """One frozen model cycle, independent of how many source messages were delivered."""
        return _at_source_phase('source_prepare', self._extract_sources, events, context,
                                arm_dispatch=arm_dispatch, source_revision=source_revision, revision_window=revision_window)

    def _extract_sources(self, events, context, *, arm_dispatch, source_revision=None, revision_window=None):
        events = tuple(events)
        if not events or len({event.id for event in events}) != len(events):
            raise ModelError('source window requires distinct primary receipts')
        if (source_revision is None)!=(revision_window is None):
            raise ModelError('source revision requires its original admitted window')
        window=events if revision_window is None else tuple(revision_window)
        if (source_revision is not None and
                (len(events)!=1 or window.count(events[0])!=1 or len({event.id for event in window})!=len(window))):
            raise ModelError('source revision requires exactly one admitted member')
        scope = events[0].scope
        if any(event.scope != scope or event.session_id != events[0].session_id for event in window):
            raise ModelError('source window crosses its admitted session or scope')
        outputs = {event.id: [] for event in events}
        records, bases = [], []
        for event in window:
            _, _, _, source, support = self.engine._source_packet(event)
            # Retain every originally admitted record in original order, but
            # only the rejected member is primary/eligible for coverage.
            records.extend(source if event.id in outputs else
                           [record|{'role':'context'} for record in source])
            bases.extend(support)
        window_ids={event.id for event in window}
        _, _, _, earlier, earlier_support = self.engine._source_packet(
            window[0], [event for event in context if event.id not in window_ids])
        catalog = prepare_support(records + earlier[1:], bases + earlier_support[1:])
        order = {event.id:i for i,event in enumerate(events)}
        identity = events[0].id
        bound = self.prepare(scope, identity, catalog, catalog.wire, arm_dispatch=arm_dispatch,
                             allow_non_durable=True, source_revision=source_revision)
        for draft, grounds in bound:
            parents = {basis.get('event_id') for basis in grounds} & order.keys()
            if not parents:
                _at_source_phase('result_binding', self._missing_primary_receipt)
            # Later explicitly cited speech is the publishing origin. All exact
            # evidence remains pinned, including any earlier primary sources.
            outputs[max(parents, key=order.__getitem__)].append((draft, grounds))
        return outputs

    @staticmethod
    def _missing_primary_receipt():
        raise ModelError('published source draft requires a primary receipt')

    def prepare(self, scope, identity, catalog, wire, *, arm_dispatch, question=None, on_handoff=None,
                allow_non_durable=False, source_revision=None):
        envelope=FrozenSourceEnvelope.bind(scope,[(identity,wire)])
        arm_dispatch(envelope.digest)
        with self.admitted_cycle() as cycle:
            try:
                if source_revision is not None and (not allow_non_durable or question is not None):
                    raise ModelError('source revision outside the ordinary leased source route')
                kwargs={} if source_revision is None else {'source_revision':source_revision}
                body = (_at_source_phase('provider_construct', cycle.construct, envelope, **kwargs)
                        if allow_non_durable and question is None else cycle.construct(envelope))
            finally:
                if on_handoff is not None:
                    on_handoff()
            review = self.review
            if allow_non_durable and question is None:
                from functools import partial
                review = partial(_at_source_phase, 'source_review', review)
            return review(cycle, envelope, catalog, body, question=question,
                               allow_non_durable=allow_non_durable,source_revision=source_revision)

    def review(self, cycle, envelope, catalog, body, *, question=None, allow_non_durable=False,
               required_basis=(), answer_scope=False, source_revision=None):
        count=len(catalog.fragments)
        def mark(step):
            if source_revision is not None:
                from .batch_attempt_diagnostics import boundary
                boundary(step)

        def checked_call(step,operation,*args,**kwargs):
            try:
                return operation(*args,**kwargs)
            except (ModelError,ValueError):
                mark(step)
                raise

        # Prior turns may resolve references, but cannot alone establish what
        # was said in this intake. Leave the question path unchanged.
        source_options = {
            fragment.option for fragment in catalog.fragments
            if catalog.records[fragment.record_index].get('role') == 'source'
        } if question is None else set()

        def anchored(draft):
            return not source_options or any(
                option in source_options for option in draft['support_fragments']
            )

        def source_rows(rows):
            if not rows:
                return []
            scoped = [draft for draft in rows if anchored(draft)]
            if not scoped:
                raise ModelError('every source draft lacks a current source fragment')
            return scoped

        required = {}
        for fragment in catalog.fragments:
            basis = catalog.bases[fragment.record_index]
            pin = (basis.get('thought_id'), basis.get('version'))
            if pin in required_basis:
                required.setdefault(pin, []).append(fragment.option)
        if set(required) != set(required_basis):
            raise ModelError('changed dependencies must be in the admitted review catalog')

        def parse(body, *, allow_empty=False):
            if type(body) is not dict or set(body)!={'thoughts','needs_detail'} or body['needs_detail'] is not None:
                raise ModelError('invalid frozen source draft envelope')
            rows=thought_drafts(body,support_count=count)
            for draft in rows:
                try:
                    bind_event_time(draft.get('event_time'), draft['support_fragments'], catalog)
                except ValueError as error:
                    raise ModelError(str(error)) from error
            if not rows and not allow_empty:
                raise ModelError('empty frozen source draft requires coverage review')
            return rows
        def require_fixed(body, rows):
            wire=body['thoughts']
            fixed=source_revision['previous']['question']
            if len(rows)!=1 or len(wire)!=1:
                mark('source_revision_repair_cardinality')
                raise ModelError('source revision must keep exactly one original fixed question slot')
            if ('question' not in wire[0] or wire[0]['question']!=fixed or rows[0].get('question')!=fixed):
                mark('source_revision_fixed_label_contract')
                raise ModelError('source revision must keep exactly one original fixed question slot')
            return rows

        def parse_initial(candidate, *, allow_empty):
            rows=source_rows(parse(candidate,allow_empty=allow_empty))
            return require_fixed(candidate,rows) if source_revision is not None else rows

        try:
            initial = parse_initial(body, allow_empty=(
                allow_non_durable and question is None and hasattr(cycle, 'source_coverage')))
        except ModelError as error:
            self.engine._emit('frozen_construct_rejected', reason='draft_contract')
            if not hasattr(cycle, 'repair_structure'):
                raise
            problem = str(error)
            coverage_review = question is None and problem == 'empty frozen source draft requires coverage review'
            if coverage_review:
                problem = 'empty utterance draft requires current source coverage review'
            def corrected():
                fixed=checked_call('source_revision_structure_wire',cycle.repair_structure,envelope,body,problem)
                return parse_initial(fixed,allow_empty=coverage_review)
            initial = _at_source_phase('draft_validation', corrected) if allow_non_durable and question is None else corrected()
        if question is not None and len(initial) != 1:
            self.engine._emit('frozen_construct_rejected', reason='draft_cardinality')
            raise ModelError('Frozen question requires exactly one draft')
        current=dict(enumerate(initial))
        attempts=dict.fromkeys(current,0)
        accepted={}
        coverage_passes = 0
        next_slot = len(current)
        coverage = getattr(cycle, 'source_coverage', None) if allow_non_durable and question is None else None
        while current or coverage is not None:
            if not current:
                gaps = checked_call('source_revision_coverage_wire',_at_source_phase,'coverage_review',
                                    coverage,envelope,tuple(sorted(accepted.items())),sorted(source_options))
                if not gaps:
                    break
                if coverage_passes >= 3:
                    mark('source_revision_coverage_exhausted')
                    raise ModelError('frozen source coverage remains unresolved after repair')
                coverage_passes += 1
                if source_revision is not None and 0 not in accepted:
                    raise ModelError('source revision did not produce a supported replacement')
                added = source_rows(parse(cycle.add_source_meanings(envelope, gaps)))
                if source_revision is not None:
                    fixed=source_revision['previous']['question']
                    if fixed is not None and any(row.get('question')==fixed for row in added):
                        raise ModelError('coverage cannot replace or duplicate the fixed revision question')
                for gap in gaps:
                    if not any(gap['option'] in row['support_fragments'] for row in added):
                        raise ModelError('coverage repair did not cite the omitted primary fragment')
                for new in added:
                    current[next_slot] = new
                    attempts[next_slot] = 0
                    next_slot += 1
            # The current versions affected the refresh even when they justify
            # dropping claims. Keep their exact bases through draft and repair.
            for draft in current.values():
                for options in required.values():
                    if not set(options).intersection(draft['support_fragments']):
                        draft['support_fragments'].extend(options)
            offered=tuple((slot, deepcopy(draft)) for slot,draft in current.items())
            drop_allowed = allow_non_durable and question is None and bool(source_options)
            review_args = {'allow_non_durable': True} if drop_allowed else {}
            if answer_scope:
                review_args['question'] = question
            event_times = [{
                'slot': slot,
                'effective': bind_event_time(draft['event_time'], draft['support_fragments'], catalog),
            } for slot, draft in offered if draft.get('event_time') is not None]
            if event_times:
                review_args['event_time_checks'] = event_times
            if required:
                review_args['refresh_causal_options'] = [opt for options in required.values() for opt in options]
            objections=tuple(checked_call('source_revision_verify_contract',cycle.verify,
                                           envelope,offered,**review_args))
            with timing.span('capture_bind_verdict'):
                rejected={}
                dropped=set()
                for ref in objections:
                    if (type(ref) is not FrozenObjection or type(ref.slot) is not int or ref.slot not in current
                            or type(ref.option) is not int or not 0<=ref.option<count
                            or ref.slot in rejected or ref.slot in dropped):
                        raise ModelError('unbound frozen source objection')
                    if ref.reason == 'not_durable':
                        if (not drop_allowed or ref.option not in source_options
                                or ref.option not in current[ref.slot]['support_fragments']):
                            raise ModelError('unbound non-durable disposition')
                        dropped.add(ref.slot)
                    elif ref.reason == 'no_requested_evidence':
                        if (not answer_scope or question is None or len(current) != 1 or accepted
                                or ref.option not in current[ref.slot]['support_fragments']
                                or not isinstance(ref.repair_hint, str) or not ref.repair_hint.strip()):
                            raise ModelError('unbound no-requested-evidence disposition')
                        self.engine._emit('frozen_answer_no_requested_evidence')
                        raise empty_material('No relevant evidence was found in admitted materials.')
                    elif ref.reason in REASONS:
                        rejected[ref.slot]=ref
                    else:
                        raise ModelError('unbound frozen source objection')
                accepted.update((slot,draft) for slot,draft in current.items()
                                if slot not in rejected and slot not in dropped)
                if dropped:
                    self.engine._emit('frozen_non_durable_slots_dropped', count=len(dropped))
            def verified():
                with timing.span('capture_bind_drafts'):
                    return self.engine._bind_constructed_drafts(
                        [accepted[slot] for slot in sorted(accepted)], catalog, question=question)[0]
            if not rejected:
                if coverage is None:
                    return verified() if accepted else []
                current = {}
                continue
            if any(attempts[slot]>=3 for slot in rejected):
                mark('source_revision_verify_unresolved')
                raise SourceDraftRepairPending('frozen source repair exhausted',verified(),
                    [{'role':'frozen_residual','slot':ref.slot,'option':ref.option,'reason':ref.reason,
                      'snapshot_sha256':envelope.digest} for ref in rejected.values()])
            for slot in rejected:
                attempts[slot]+=1
            with timing.span('capture_repair'):
                supplied=checked_call('source_revision_repair_wire',cycle.repair,
                                      envelope.digest,tuple(rejected.values()))
                if type(supplied) is not dict or set(supplied)!=set(rejected):
                    mark('source_revision_repair_cardinality')
                    raise ModelError('frozen repair must revise exactly the rejected slots')
                current={}
                def parse_slot(slot,body):
                    repaired=checked_call('source_revision_repair_draft_contract',parse,body)
                    if source_revision is not None and slot==0:
                        require_fixed(body,repaired)
                    if len(repaired) != 1:
                        mark('source_revision_repair_cardinality')
                        raise ModelError('frozen repair must return one draft per slot')
                    if not anchored(repaired[0]):
                        mark('source_revision_repair_missing_primary')
                        raise ModelError('repaired source draft lacks a current source fragment')
                    return repaired[0]
                for slot, body in supplied.items():
                    try:
                        current[slot] = parse_slot(slot,body)
                    except ModelError as error:
                        if not hasattr(cycle, 'repair_structure'):
                            raise
                        corrected=checked_call('source_revision_structure_wire',cycle.repair_structure,
                                               envelope,body,str(error),slot=slot)
                        current[slot]=parse_slot(slot,corrected)
        if source_revision is not None and 0 not in accepted:
            raise ModelError('source revision did not produce a supported replacement')
        return self.engine._bind_constructed_drafts(
            [accepted[slot] for slot in sorted(accepted)], catalog, question=question)[0]

    def resume(self,event,context,accepted,feedback):
        # Never silently create a replacement cycle after a sealed, exhausted
        # invocation or adopt an unrelated existing/legacy checkpoint.
        raise ModelError('frozen source checkpoint requires explicit recovery')

