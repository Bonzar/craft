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

    def extract_sources(self, events, context, *, arm_dispatch, source_revision=None, revision_window=None, comparison_hints=None, observe_rejection=None):
        """One frozen model cycle, independent of how many source messages were delivered."""
        return _at_source_phase('source_prepare', self._extract_sources, events, context,
                                arm_dispatch=arm_dispatch, source_revision=source_revision, revision_window=revision_window,
                                comparison_hints=comparison_hints, observe_rejection=observe_rejection)

    def _extract_sources(self, events, context, *, arm_dispatch, source_revision=None, revision_window=None, comparison_hints=None, observe_rejection=None):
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
        def retain_rejected(draft, grounds, reason):
            parents = {basis.get('event_id') for basis in grounds} & order.keys()
            if not parents:
                _at_source_phase('result_binding', self._missing_primary_receipt)
            observe_rejection(max(parents,key=order.__getitem__),('frozen_source',draft,grounds,(reason,)))
        bound = self.prepare(scope, identity, catalog, catalog.wire, arm_dispatch=arm_dispatch,
                             allow_non_durable=True, source_revision=source_revision,
                             comparison_hints=comparison_hints,comparison_events=events,
                             retain_rejected=retain_rejected if observe_rejection is not None else None)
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
                allow_non_durable=False, source_revision=None,comparison_hints=None,comparison_events=(),retain_rejected=None):
        envelope=FrozenSourceEnvelope.bind(scope,[(identity,wire)])
        arm_dispatch(envelope.digest)
        with self.admitted_cycle() as cycle:
            try:
                if source_revision is not None and (not allow_non_durable or question is not None):
                    raise ModelError('source revision outside the ordinary leased source route')
                kwargs={} if source_revision is None else {'source_revision':source_revision}
                if comparison_hints is not None:
                    from .frozen_application_cycle import FrozenApplicationCycle
                    if type(cycle) is FrozenApplicationCycle:
                        kwargs['comparison_sidecar']=True
                body = (_at_source_phase('provider_construct', cycle.construct, envelope, **kwargs)
                        if allow_non_durable and question is None else cycle.construct(envelope))
            finally:
                if on_handoff is not None:
                    on_handoff()
            if comparison_hints is not None and type(body) is dict and 'comparison_refs' in body:
                from .prospective_capture import comparison_sidecar
                body=dict(body)
                comparison_hints.update(comparison_sidecar(body.pop('comparison_refs'),catalog,comparison_events))
            review = self.review
            if allow_non_durable and question is None:
                from functools import partial
                review = partial(_at_source_phase, 'source_review', review)
            return review(cycle, envelope, catalog, body, question=question,
                               allow_non_durable=allow_non_durable,source_revision=source_revision,
                               comparison_hints=comparison_hints,retain_rejected=retain_rejected)

    def revise_recovered_group(self,event,verified,rejected_index,feedback,*,arm_dispatch):
        """Rebuild the whole source-local group after an independent native NO."""
        from .batch_attempt_diagnostics import boundary
        from .frozen_application_cycle import FrozenApplicationCycle
        _,_,_,records,bases=self.engine._source_packet(event)
        catalog=prepare_support(records,bases)
        envelope=FrozenSourceEnvelope.bind(event.scope,[(event.id,catalog.wire)])
        def pin(b):
            return b.get('event_id'),b.get('span'),b.get('meaning')
        parts=[]
        for fragment in catalog.fragments:
            _,(part,)=catalog.resolve([fragment.option])
            parts.append((fragment.option,pin(part)))
        offered=[]
        for index,(draft,grounds) in enumerate(verified):
            options=[]
            for ground in grounds:
                match=[option for option,basis in parts if basis==pin(ground)]
                if len(match)!=1:
                    raise ModelError('recovered group repair requires exact admitted source fragments')
                options.append(match[0])
            if not options or len(options)!=len(set(options)):
                raise ModelError('recovered group repair requires distinct exact source references')
            offered.append((index,dict(draft,support_fragments=options)))

        arm_dispatch(envelope.digest)
        with self.admitted_cycle() as cycle:
            if type(cycle) is not FrozenApplicationCycle:
                raise ModelError('recovered group repair requires a native cycle')
            boundary('source_revision_group_child_repair')
            result=cycle.revise_recovered_group(envelope,offered,rejected_index,feedback)
            if type(result) is not dict or set(result)!={'thoughts','needs_detail'} or result['needs_detail'] is not None:
                raise ModelError('invalid recovered group replacement shape')
            drafts=thought_drafts(result,support_count=len(catalog.fragments))
            if (len(drafts)!=len(offered) or any(draft.get('question')!=original.get('question')
                    or draft.get('event_time') is not None for draft,(_,original) in zip(drafts,offered))):
                raise ModelError('recovered group replacement changed its cardinality, labels or time lane')
            normalized=lambda value:tuple(value['text'].casefold().split())
            previous=offered[rejected_index][1]
            if any(normalized(draft)==normalized(previous) and
                    set(draft['support_fragments'])==set(previous['support_fragments']) for draft in drafts):
                boundary('source_revision_group_unchanged')
                raise ModelError('recovered group resubmitted rejected text and grounds')
            current=tuple(enumerate(drafts))
            options=sorted(option for option,_ in parts)
            boundary('source_revision_group_review')
            objections=cycle.verify(envelope,current,recovered_source_distinctness=options)
            if objections:
                raise ModelError('recovered group replacement is not independently supported and distinct')
            boundary('source_revision_coverage_wire')
            if cycle.source_coverage(envelope,current,options):
                raise ModelError('recovered group replacement omitted supported current meaning')
            return self.engine._bind_constructed_drafts(drafts,catalog)[0]

    def review(self, cycle, envelope, catalog, body, *, question=None, allow_non_durable=False,
               required_basis=(), answer_scope=False, source_revision=None,comparison_hints=None,retain_rejected=None):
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
        history_reviewed=False
        pending_history=None
        coverage = getattr(cycle, 'source_coverage', None) if allow_non_durable and question is None else None
        def history_review():
            # Comparison pins are not facts or an instruction to create versions.
            # Only opens an optional, independently verified reconciliation.
            from .native_assertion_check import _raw_pin
            pinned={}
            events={}
            for option in source_options:
                _,(basis,)=catalog.resolve([option])
                events[option]=basis.get('event_id')
                pinned[_raw_pin(basis)]=option
            hints=[]
            for pair in (comparison_hints or {}).values():
                if type(pair) is not tuple or len(pair)!=2 or any(pin not in pinned for pin in pair):
                    continue
                later,earlier=(pinned[pin] for pin in pair)
                single=lambda options: earlier in options and all(events.get(x)==events[earlier] for x in options)
                if not any(single(draft['support_fragments']) for draft in accepted.values()):
                    hints.append(dict(earlier_option=earlier,later_option=later))
            return hints,events
        while current or coverage is not None:
            if not current:
                if comparison_hints:
                    from .frozen_application_cycle import FrozenApplicationCycle
                    if type(cycle) is FrozenApplicationCycle:
                        flagged,owners=history_review()
                        if flagged:
                            if not history_reviewed and len(flagged)==1:
                                history_reviewed=True
                                listing=flagged[0]
                                earlier,later=listing['earlier_option'],listing['later_option']
                                later_event=owners[later]
                                # A comparison referring to an earlier source without its own
                                # approved draft cannot enroll downstream prospective history
                                # unless this complete pair is independently approved.
                                comparison=comparison_hints.pop(later_event)
                                member_events={owners[earlier],later_event}
                                affected={
                                    slot:d for slot,d in accepted.items()
                                    if any(o in (earlier,later) for o in d['support_fragments'])
                                    and all(owners.get(o) in member_events for o in d['support_fragments'])}
                                if 0<len(affected)<=2 and all(d.get('question') is None and d.get('event_time') is None
                                                              for d in affected.values()):
                                    result=cycle.reconcile_report_history(envelope,listing,
                                                                        deepcopy(list(affected.values())))
                                    try:
                                        proposed=source_rows(parse({k:v for k,v in result.items()
                                            if k!='history_disposition'},allow_empty=True)) if (
                                            type(result) is dict and result.get('history_disposition')=='refinement') else []
                                    except ModelError:
                                        # Only a returned, malformed optional proposal is
                                        # discarded. Provider/lease failures must propagate.
                                        proposed=[]
                                    def side(d,option):
                                        chosen=d['support_fragments']
                                        return option in chosen and all(owners.get(o)==owners[option] for o in chosen)
                                    if (len(proposed)==2 and all(d.get('question') is None and d.get('event_time') is None
                                                                for d in proposed)
                                            and sum(side(d,earlier) for d in proposed)==1
                                            and sum(side(d,later) for d in proposed)==1):
                                        # Keep the original approved slots until the whole
                                        # proposed replacement passes independent verification.
                                        earlier_slot=next(next_slot+i for i,d in enumerate(proposed) if side(d,earlier))
                                        current_slot=next(next_slot+i for i,d in enumerate(proposed) if side(d,later))
                                        pending_history=(tuple(affected),{'slot':earlier_slot,
                                            'current_slot':current_slot,'earlier_option':earlier,'later_option':later,
                                            'displaced_drafts':deepcopy(list(affected.items()))},later_event,comparison)
                                        for d in proposed:
                                            current[next_slot]=d
                                            attempts[next_slot]=0
                                            next_slot+=1
                                        continue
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
                added = source_rows(parse(cycle.add_source_meanings(envelope,gaps)))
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
            if pending_history is not None:
                review_args['historical_report']=pending_history[1]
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
            verdict=checked_call('source_revision_verify_contract',cycle.verify,
                                 envelope,offered,**review_args)
            objections,pair_approved=(verdict if pending_history is not None else (verdict,False))
            objections=tuple(objections)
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
                if pending_history is not None:
                    replaced,_historical_report,later_event,comparison=pending_history
                    pending_history=None
                    if not pair_approved or rejected or dropped:
                        # Neither proposal member may escape a failed replacement.
                        # The next pass reviews coverage of the unchanged drafts.
                        current={}
                        continue
                    comparison_hints[later_event]=comparison
                    for slot in replaced:
                        del accepted[slot]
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
                if retain_rejected is not None:
                    for slot,ref in rejected.items():
                        [(draft,grounds)]=self.engine._bind_constructed_drafts(
                            [current[slot]],catalog,question=question)[0]
                        retain_rejected(draft,grounds,ref.reason)
                    return verified() if accepted else []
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
        if source_revision is not None and len(accepted)>1:
            # Every slot already passed its own evidence review. A fresh whole
            # view can reject an overlapping paraphrase or partial second claim.
            mark('source_revision_group_review')
            group=tuple(sorted(accepted.items()))
            objections=cycle.verify(envelope,group,recovered_source_distinctness=sorted(source_options))
            if objections:
                raise ModelError('revised source thoughts are not independently supported and distinct')
        return self.engine._bind_constructed_drafts(
            [accepted[slot] for slot in sorted(accepted)], catalog, question=question)[0]

    def resume(self,event,context,accepted,feedback):
        # Never silently create a replacement cycle after a sealed, exhausted
        # invocation or adopt an unrelated existing/legacy checkpoint.
        raise ModelError('frozen source checkpoint requires explicit recovery')

