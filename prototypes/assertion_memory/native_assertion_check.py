"""Unregistered assertion-choice wire contract; no worker or provider calls."""
from contextlib import contextmanager,nullcontext
from copy import deepcopy
from .model import ModelError
from dataclasses import dataclass

from .batch_failure_reason import ADVISORY_REASONS as ADVISORY_CODES
def _object(fields):
    return {'type':'object','properties':fields,'required':list(fields),'additionalProperties':False}


_YES=_object({'decision':{'type':'string','enum':['yes']}})
_NO=_object({'decision':{'type':'string','enum':['no']},
             'reason':{'type':'string','enum':list(ADVISORY_CODES)},
             'hint':{'type':['string','null']}})


def ready(host_report):
    return (type(host_report) is dict and host_report.get('ready_to_write') is True
            and host_report.get('category')=='ready')


def verdict_schema(host_report):
    # App Server strict mode needs a root object; a tagged union can be nested.
    options=deepcopy([_YES,_NO])
    return _object({'verdict':{'anyOf':options} if ready(host_report) else options[1]})


class VerdictContractError(ValueError):
    def __init__(self,field,category):
        super().__init__('invalid binary verdict')
        self.field=field
        self.category=category


def decode_verdict(value):
    """Validate a single decision. Diagnostics never include returned values."""
    if type(value) is not dict or set(value)!={'verdict'}:
        raise VerdictContractError('verdict','root_shape')
    verdict=value['verdict']
    if type(verdict) is not dict:
        raise VerdictContractError('verdict','expected_object')
    decision=verdict.get('decision')
    if decision not in ('yes','no'):
        raise VerdictContractError('decision','enum')
    if decision=='yes':
        if set(verdict)!={'decision'}:
            raise VerdictContractError('verdict','yes_fields')
        return True,None,None
    if set(verdict)!={'decision','reason','hint'}:
        raise VerdictContractError('verdict','no_fields')
    reason,hint=verdict['reason'],verdict['hint']
    if reason not in ADVISORY_CODES:
        raise VerdictContractError('reason','enum')
    if hint is not None:
        if type(hint) is not str:
            raise VerdictContractError('hint','expected_string_or_null')
        if len(hint)>240:
            raise VerdictContractError('hint','over_limit')
        if not hint.strip() or not hint.isprintable():
            raise VerdictContractError('hint','not_printable_text')
    return False,reason,hint


def effective_verdict(sealed_packet, current_packet, host_report, value):
    """Validate the wire verdict and match the trusted host packet fingerprints."""
    yes,_,_=decode_verdict(value)
    checked_current=(type(sealed_packet) is bytes and len(sealed_packet)==32
                     and type(current_packet) is bytes and current_packet==sealed_packet)
    return checked_current and ready(host_report) and yes


class SealedAssertionRequest(dict):
    """In-process role marker, never a wire field."""


class ClosedCatalog:
    """Projected by a trusted admission caller; never accept externally supplied rows."""
    def __init__(self, prior_heads, source_spans, *, exact_read_snapshot):
        from hashlib import sha256
        import json
        if (type(exact_read_snapshot) is not str or len(exact_read_snapshot)!=64
                or any(c not in '0123456789abcdef' for c in exact_read_snapshot)):
            raise ValueError('snapshot is not sealed')
        if len(prior_heads)>64 or not 1<=len(source_spans)<=64:
            raise ValueError('unsupported catalog bound')
        self._prior=[]
        for identity,version,text in prior_heads:
            if (type(identity) is not str or type(version) is not int or version<1
                    or type(text) is not str or not text or len(text)>8000):
                raise ValueError('invalid admitted prior')
            self._prior.append((identity,version,text))
        self._source=[]
        for option,event_id,raw,start,end in source_spans:
            if (type(option) is not int or option<0 or type(event_id) is not str or type(raw) is not str or type(start) is not int
                    or type(end) is not int or not 0<=start<end<=len(raw) or end-start>8000):
                raise ValueError('invalid admitted source span')
            self._source.append((option,event_id,start,end,raw[start:end]))
        if len({item[0] for item in self._source})!=len(self._source):
            raise ValueError('duplicate admitted source option')
        values=[exact_read_snapshot,self._prior,self._source]
        self._prior,self._source=tuple(self._prior),tuple(self._source)
        self._read_snapshot=exact_read_snapshot
        self._snapshot=sha256(json.dumps(values,sort_keys=True).encode()).hexdigest()

    def project(self, proposal):
        if type(proposal) is not dict or proposal.get('action') not in ('new','repeat','update','successor'):
            raise ValueError('unreadable assertion choice')
        action=proposal['action']
        picked=proposal.get('candidate')
        candidate=None
        category='ready'
        if action=='new':
            if picked is not None: category='assertion_candidate_unexpected'
        elif type(picked) is int and 1<=picked<=len(self._prior):
            ident,version,text=self._prior[picked-1]
            candidate={'option':picked,'thought_id':ident,'version':version,'text':text}
        else: category='assertion_candidate_unavailable'
        links=proposal.get('causes')
        by_option={item[0]:item[1:] for item in self._source}
        valid=[] if type(links) is not list else sorted(
            {i for i in links if type(i) is int and i in by_option})
        if not valid or len(valid)!=len(links) or set(proposal)!={'action','candidate','causes'}:
            category='assertion_cause_unavailable'
        evidence=[{'option':i,'event_id':e,'span':[s,t],'text':text}
                  for i in valid for e,s,t,text in [by_option[i]]]
        return {'action':action,'candidate':candidate,'causes':evidence,'snapshot':self._snapshot,
                'mechanical':{'ready_to_write':category=='ready','category':category}}


def project_assertion_check(catalog, proposal, verified_draft=None):
    """Project the same closed-catalog and source-slot diagnostics for both roles."""
    packet=catalog.project(proposal)
    if verified_draft is not None:
        packet['draft']={k:verified_draft[k] for k in ('text','event_time') if k in verified_draft}
        if packet['action']=='new' and packet['mechanical']['ready_to_write']:
            expected=sorted((event,start,end,raw) for _,event,start,end,raw in catalog._source)
            actual=sorted((row['event_id'],*row['span'],row['text']) for row in packet['causes'])
            if actual!=expected or len(set(expected))!=len(expected):
                packet['mechanical']={'ready_to_write':False,'category':'source_create_incomplete_basis'}
        if verified_draft.get('question') is not None:
            packet['draft']['question']=verified_draft['question']
            if packet['action']=='repeat' and packet['mechanical']['ready_to_write']:
                # This scoped path permits an exact repeat, not a rename, update, or
                # paraphrase inferred by code. Semantic label coverage belongs to Reviewer.
                reason=None
                label=verified_draft['question']
                if type(label) is not str or not label or label!=label.strip():
                    reason='source_question_repeat_label_unusable'
                elif packet['candidate']['text']!=verified_draft['text']:
                    reason='source_question_repeat_target_changed'
                elif [row['option'] for row in packet['causes']]!=sorted(item[0] for item in catalog._source):
                    reason='source_question_repeat_incomplete_basis'
                if reason is not None:
                    packet['mechanical']={'ready_to_write':False,'category':reason}
        packet['comparison']=[{'option':i,'thought_id':key,'version':v,'text':t}
                              for i,(key,v,t) in enumerate(catalog._prior,1)]
    return packet


def check_native_assertion(session, catalog, proposal, *, still_current, verified_draft=None, _feedback=None):
    """Internal optional path only; accepts no claimant-supplied technical result."""
    from hashlib import sha256
    import json
    from .frozen_craft_runner import NativeSession
    from .batch_attempt_diagnostics import (boundary, checker_envelope, checker_started,
        checker_outcome, checker_disposition)
    if type(session) is not NativeSession or session.role!='reviewer' or not session.external:
        raise ValueError('a scoped external reviewer is required')
    if type(catalog) is not ClosedCatalog:
        raise ValueError('a closed admitted catalog is required')
    packet=project_assertion_check(catalog,proposal,verified_draft)
    if not still_current(catalog):
        packet={'action':packet['action'],'candidate':None,'causes':[],'snapshot':packet['snapshot'],
                'mechanical':{'ready_to_write':False,'category':'assertion_snapshot_stale'}}
    frozen=sha256(json.dumps(packet,sort_keys=True).encode()).digest()
    observed=checker_started(packet['action'],packet['mechanical']['category'])
    result=session._sealed_assertion_check(packet)
    if not still_current(catalog):
        checker_outcome(observed,'stale_after')
        boundary('native_checker_snapshot')
        return False
    current=sha256(json.dumps(packet,sort_keys=True).encode()).digest()
    try:
        yes,reason,hint=decode_verdict(result)
        if yes and not ready(packet['mechanical']):
            raise VerdictContractError('decision','yes_mechanically_disallowed')
    except VerdictContractError as error:
        checker_outcome(observed,'invalid')
        checker_envelope(error.category)
        from logging import getLogger
        getLogger(__name__).warning(
            'Assertion checker output rejected: field=%s category=%s',error.field,error.category)
        if error.category=='yes_mechanically_disallowed':
            return False
        raise
    checker_outcome(observed,'packet_changed' if frozen!=current else 'yes' if yes else 'no')
    approved=frozen==current and ready(packet['mechanical']) and yes
    if (_feedback is not None and frozen==current and not yes
            and packet['mechanical']['category']!='assertion_snapshot_stale'):
        if observed is not None:
            checker_disposition('checker_no')
        _feedback({'reason':reason,'hint':hint,
                   'mechanical':deepcopy(packet['mechanical'])})
    elif observed is not None and not approved:
        checker_disposition('no_feedback')
    return approved

def catalog_from_research(research, envelope, *, validate_live=False):
    """Only the exact existing bounded and closed QuestionResearch can issue handles."""
    from .capture_question_research import QuestionResearch
    from .model import ModelError
    if type(research) is not QuestionResearch:
        raise ModelError('assertion catalog is not admitted and sealed')
    selection=research.selection
    scope=selection.context['scopes']
    if (not research.assertion
            or not selection.capture_bound or not selection.agent_bound
            or not selection.capture_reads_closed or not scope or len(scope)!=1
            or research.envelope().digest!=envelope.digest):
        raise ModelError('assertion catalog is not admitted and sealed')
    canonical=selection.thoughts
    priors=[]
    for identity,row in sorted(research.opened.items()):
        try:
            permitted=research.existing_answer(identity)
        except ModelError:
            continue
        if permitted is row and selection.get(identity,row.version)==row:
            if validate_live and canonical.get(identity)!=row:
                raise ModelError('assertion prior changed since snapshot')
            priors.append((identity,row.version,row.text))
    support=research.catalog()
    source=[]
    with research.engine.store.transaction() as db:
        for option in support.options_for_bases(research.assertion[2]):
            _,(basis,)=support.resolve([option])
            event_id=basis.get('event_id')
            if not selection.permits_capture_event(event_id):
                raise ModelError('assertion cause is outside admitted scope')
            row=db.execute('SELECT scope,prompt FROM memory_raw_events WHERE id=?',(event_id,)).fetchone()
            start,end=(basis['span'][k] for k in ('start','end'))
            if (row is None or row['scope']!=scope[0] or not 0<=start<end<=len(row['prompt'])
                    or row['prompt'][start:end]!=basis['meaning']):
                raise ModelError('assertion cause changed since snapshot')
            source.append((option,event_id,row['prompt'],start,end))
    return ClosedCatalog(priors,source,exact_read_snapshot=envelope.digest)


def current_research_catalog(research, envelope, catalog):
    from .model import ModelError
    try:
        current=catalog_from_research(research,envelope,validate_live=True)
    except (ValueError,ModelError):
        return False
    return current._snapshot==catalog._snapshot


@dataclass(frozen=True)
class _RepeatApproval:
    """Private in-process authorization, not a durable retry or live route."""
    _research: object
    _envelope: object
    _catalog: ClosedCatalog
    _queue: object
    _claim: object
    _claim_identity: tuple
    _target: tuple
    _sources: tuple
    _reviewed_text_label: tuple | None = None

    def assert_publication(self,db,plan):
        from .batch_failure_reason import tag_publication_drift
        from .model import ModelError
        from .thought_store import ThoughtConflict
        if (plan.research is not self._research
                or self._queue.store is not plan.research.engine.store or not db.in_transaction
                or _lease_identity(self._claim)!=self._claim_identity
                or plan.reused is None or (plan.reused.id,plan.reused.version)!=self._target
                or plan.target is not None or plan.verified or plan.question_origin is not None
                or plan.whole_refresh is not None or plan.answered_question is not None
                or (self._reviewed_text_label is not None and
                    _source_text_label(self._research.assertion[0])!=self._reviewed_text_label)
                or plan.origin.get('event_id')!=self._claim.job.event_id
                or plan.origin.get('scope')!=self._research.selection.context['scopes'][0]
                or tuple(_raw_pin(b) for b in plan.repeated_sources)!=self._sources):
            raise tag_publication_drift(ModelError('sealed repeat does not bind publication'),
                                        'scope_or_material')
        _assert_repeat_lease(db,self._queue,self._claim)
        if not current_research_catalog(self._research,self._envelope,self._catalog):
            raise tag_publication_drift(ThoughtConflict('sealed repeat evidence changed before publication'),
                                        'snapshot_changed')



def _lease_identity(claim):
    return claim.job.id,claim.job.event_id,claim.token


def _assert_repeat_lease(db,queue,claim):
    from .queue import LeaseLost
    queue._assert_owned(db,claim)
    row=db.execute("SELECT event_id, status, phase FROM memory_capture_jobs WHERE id=?",
                   (claim.job.id,)).fetchone()
    if row is None or tuple(row)!=(claim.job.event_id,'running','extract'):
        raise LeaseLost('sealed repeat source claim changed')


def _raw_pin(basis):
    return (basis['event_id'],basis['span']['start'],basis['span']['end'],basis['meaning'])


def _source_text_label(draft):
    return draft['text'],draft.get('question')


def review_claimed_repeat(cycle, envelope, research, proposal, queue, claim, *, _diagnose=False,_feedback=None,_verified_draft=None):
    """Only an in-process caller with the exact stock source lease may ask for a repeat approval."""
    from .model import ModelError
    observe=(_checked_phase if _diagnose else lambda _:nullcontext())
    with observe('binding_scope'):
        if (envelope is not cycle._envelope or queue.store is not research.engine.store
                or not research.selection.permits_capture_event(claim.job.event_id)
                or proposal.get('action')!='repeat'):
            raise ModelError('repeat review requires the admitted source lease')
    claim_identity=_lease_identity(claim)
    reviewed_text_label=None if _verified_draft is None else _source_text_label(_verified_draft)
    with observe('binding_lease'):
        with queue.store.transaction() as db:
            _assert_repeat_lease(db,queue,claim)
    with observe('binding_catalog'):
        catalog=catalog_from_research(research,envelope)
    with observe('binding_projection'):
        packet=project_assertion_check(catalog,proposal,_verified_draft)
    verify=(_checked_checker if _diagnose else
            lambda c,m,p,**kw:check_native_assertion(c._review_session(),m,p,**kw))
    approved=verify(cycle,catalog,proposal,
         still_current=lambda bound:current_research_catalog(research,envelope,bound)
             and (reviewed_text_label is None or
                  _source_text_label(research.assertion[0])==reviewed_text_label),
         verified_draft=_verified_draft,_feedback=_feedback)
    from .batch_attempt_diagnostics import checker_disposition
    if not approved:
        return None
    if _lease_identity(claim)!=claim_identity:
        checker_disposition('lease_changed_after_yes')
        return None
    if any(x['event_id']!=claim.job.event_id for x in packet['causes']):
        checker_disposition('cause_not_member_after_yes')
        return None
    checker_disposition('approved')
    target=packet['candidate']
    pins=tuple((x['event_id'],*x['span'],x['text']) for x in packet['causes'])
    return _RepeatApproval(research,envelope,catalog,queue,claim,claim_identity,
                           (target['thought_id'],target['version']),pins,reviewed_text_label)


@dataclass(frozen=True)
class _CreateApproval:
    """Private one-slot approval, consumed only at existing worker completion."""
    plan: object
    envelope: object
    catalog: ClosedCatalog
    queue: object
    claim_identity: tuple
    material_sha256: str

    def assert_worker_slot(self, db, queue, claim, event):
        from .batch_failure_reason import tag_publication_drift
        from .model import ModelError
        from .thought_store import ThoughtConflict
        if (queue is not self.queue or self.plan.research.engine.store is not queue.store
                or _lease_identity(claim)!=self.claim_identity
                or event.id!=claim.job.event_id or event.scope!=self.plan.research.selection.context['scopes'][0]
                or event.session_id!=self.plan.origin.get('session_id')
                or _create_material_hash(self.plan)!=self.material_sha256):
            raise tag_publication_drift(ModelError('sealed create does not bind publication'),
                                        'scope_or_material')
        _assert_repeat_lease(db,queue,claim)
        if not current_research_catalog(self.plan.research,self.envelope,self.catalog):
            raise tag_publication_drift(ThoughtConflict('sealed create evidence changed before publication'),
                                        'snapshot_changed')


def _create_material_hash(plan):
    from hashlib import sha256
    import json
    return sha256(json.dumps([plan.origin,plan.verified],sort_keys=True,
                             ensure_ascii=True,allow_nan=False).encode()).hexdigest()


def review_claimed_create(cycle, envelope, research, proposal, queue, claim, *,
                          _diagnose=False,_allow_verified_label=False,_feedback=None):
    """Review one already-verified new assertion. No edits/semantic matching."""
    from .capture_question_research import PreparedProcessing
    from .model import ModelError
    observe=(_checked_phase if _diagnose else lambda _:nullcontext())
    with observe('binding_scope'):
        if (envelope is not cycle._envelope or queue.store is not research.engine.store
                or not research.selection.permits_capture_event(claim.job.event_id)
                or proposal.get('action')!='new'):
            raise ModelError('create review requires the admitted source lease')
    identity=_lease_identity(claim)
    with observe('binding_lease'):
        with queue.store.transaction() as db:
            _assert_repeat_lease(db,queue,claim)
    with observe('binding_source'):
        event=queue.get_event(claim.job.event_id)
        if event is None:
            raise ModelError('sealed create source unavailable')
    with observe('binding_draft'):
        draft=deepcopy(research.assertion[0])
        if not draft.get('text') or 'question' not in draft:
            raise ModelError('sealed create requires one source draft')
        label=draft['question']
        if label is not None:
            from .thought_engine_contract import semantic_text
            if not _allow_verified_label or label!=semantic_text(label,'source question'):
                raise ModelError('sealed create requires an admitted normalized source question')
    with observe('binding_catalog'):
        catalog=catalog_from_research(research,envelope)
    # The checker sees this exact verified draft and all admitted alternatives.
    proposal=deepcopy(proposal)
    def still_current(bound):
        return research.assertion[0]==draft and current_research_catalog(research,envelope,bound)
    verify=(_checked_checker if _diagnose else
            lambda c,m,p,**kw:check_native_assertion(c._review_session(),m,p,**kw))
    approved=verify(cycle,catalog,proposal,
                                   still_current=still_current,verified_draft=draft,_feedback=_feedback)
    from .batch_attempt_diagnostics import checker_disposition
    if not approved:
        return None
    if _lease_identity(claim)!=identity:
        checker_disposition('lease_changed_after_yes')
        return None
    packet=catalog.project(proposal)
    if any(x['event_id']!=event.id for x in packet['causes']):
        checker_disposition('cause_not_member_after_yes')
        return None
    grounds=[{'event_id':x['event_id'],'span':dict(zip(('start','end'),x['span'])),
              'meaning':x['text']} for x in packet['causes']]
    # Selection order is not material. Require exact verified raw pins with no
    # missing, extra or duplicate spans, and publish in original verified order.
    verified=list(research.assertion[1])
    expected=[_raw_pin(b) for b in verified]
    selected=[_raw_pin(b) for b in grounds]
    if len(set(expected))!=len(expected) or sorted(selected)!=sorted(expected):
        checker_disposition('basis_mismatch_after_yes')
        return None
    checker_disposition('approved')
    origin=research.engine._source_packet(event)[2]
    plan=PreparedProcessing(research,origin,verified=((draft,verified),))
    return _CreateApproval(plan,envelope,catalog,queue,identity,_create_material_hash(plan))


@dataclass(frozen=True)
class _WindowRepeatSlot:
    plan: object
    approval: _RepeatApproval


_CHECKED_PHASES=frozenset(('main_wire','main_contract','post_main_binding','checker_session',
                           'checker_wire_or_verdict','post_check_slot','binding_scope','binding_lease',
                           'binding_source','binding_draft','binding_catalog','binding_projection',
                           'main_repair_unchanged'))


def checked_window_failure_phase(error):
    phase=getattr(error,'_checked_window_phase',None)
    return phase if type(phase) is str and phase in _CHECKED_PHASES else None


@contextmanager
def _checked_phase(phase):
    try:
        yield
    except Exception as error:
        # Keep exact exception identity/type (e.g. provider-unavailable or lease)
        # so the existing worker decides its ordinary failure disposition.
        if checked_window_failure_phase(error) is None:
            try:
                error._checked_window_phase=phase
            except (AttributeError,TypeError):
                pass
        raise


def _checked_checker(cycle,catalog,proposal,**kwargs):
    with _checked_phase('checker_session'):
        session=cycle._review_session()
    with _checked_phase('checker_wire_or_verdict'):
        return check_native_assertion(session,catalog,proposal,**kwargs)


def checked_window_slot(slot, bound, member_ids):
    """Bind a checked action to the existing independent per-member extraction."""
    from .model import ModelError
    if (type(slot) not in (_CreateApproval,_WindowRepeatSlot,_UpdateApproval) or len(bound)!=1
            or type(slot) is _WindowRepeatSlot and type(slot.approval) is not _RepeatApproval):
        raise ModelError('expected one checked native slot per nonempty member')
    draft,bases=bound[0]
    _,full,required=slot.plan.research.assertion
    if (slot.plan.research.assertion[0]!=draft
            or tuple(_raw_pin(b) for b in full)!=tuple(_raw_pin(b) for b in bases)
            or not required):
        raise ModelError('checked native slot changed verified window material')
    if type(slot) in (_WindowRepeatSlot,_UpdateApproval):
        target=slot.plan.reused if type(slot) is _WindowRepeatSlot else slot.plan.target
        prior_origin=target.origin.get('event_id') if target is not None else None
        if not prior_origin or prior_origin in member_ids:
            raise ModelError('window mutation requires an independently stored prior')
    return slot


@dataclass(frozen=True)
class _UpdateApproval(_CreateApproval):
    target: tuple

    def assert_worker_slot(self, db, queue, claim, event):
        super().assert_worker_slot(db,queue,claim,event)
        from .thought_store import ThoughtConflict
        current=self.plan.research.selection.thoughts.get(self.target[0])
        if self.plan.target is None or (self.plan.target.id,self.plan.target.version)!=self.target or current!=self.plan.target:
            raise ThoughtConflict('sealed update target changed before publication')


def review_claimed_update(cycle, envelope, research, proposal, queue, claim):
    """Narrow complete replacement only; partial/temporal revisions stay legacy."""
    from .capture_question_research import PreparedProcessing
    from .model import ModelError
    if (envelope is not cycle._envelope or queue.store is not research.engine.store
            or not research.selection.permits_capture_event(claim.job.event_id)
            or proposal.get('action')!='update'):
        raise ModelError('update review requires the admitted source lease')
    identity=_lease_identity(claim)
    with queue.store.transaction() as db:
        _assert_repeat_lease(db,queue,claim)
    event=queue.get_event(claim.job.event_id)
    if event is None:
        raise ModelError('sealed update source unavailable')
    draft=deepcopy(research.assertion[0])
    if not draft.get('text') or 'question' not in draft or draft['question'] is not None:
        raise ModelError('sealed update requires one complete source assertion')
    catalog=catalog_from_research(research,envelope)
    proposal=deepcopy(proposal)
    packet=catalog.project(proposal)
    approved=check_native_assertion(cycle._review_session(),catalog,proposal,
        still_current=lambda opt:research.assertion[0]==draft and current_research_catalog(research,envelope,opt),
        verified_draft=draft)
    if not approved or _lease_identity(claim)!=identity or not packet['candidate']:
        return None
    if any(x['event_id']!=event.id for x in packet['causes']):
        return None
    goods=[{'event_id':x['event_id'],'span':dict(zip(('start','end'),x['span'])),
            'meaning':x['text']} for x in packet['causes']]
    if tuple(_raw_pin(b) for b in goods)!=tuple(_raw_pin(b) for b in research.assertion[1]):
        return None
    candidate=packet['candidate']
    target=research.existing_answer(candidate['thought_id'])
    if (target.version!=candidate['version'] or target.origin.get('session_id')!=event.session_id
            or target.question is not None or target.text==draft['text']
            or target.metadata.get('event_time') is not None or draft.get('event_time') is not None):
        return None
    # Legacy version write remains authoritative; carry exact previous
    # version as provenance, but do not generate new prose or other evidence.
    verified=((draft,[*goods,research.engine._basis(target)]),)
    plan=PreparedProcessing(research,dict(target.origin),verified=verified,target=target)
    return _UpdateApproval(plan,envelope,catalog,queue,identity,_create_material_hash(plan),
                           (target.id,target.version))


class SealedAssertionMainRequest(dict):
    """Internal dispatch marker, not a field issued to a provider."""


MAIN_PROPOSAL_SCHEMA={
    'type':'object','additionalProperties':False,
    'properties':{'action':{'type':'string','enum':['new','repeat']},
                  'candidate':{'type':['integer','null']},
                  'causes':{'type':'array','items':{'type':'integer'}}},
    'required':['action','candidate','causes'],
}


def checked_source_slot_admission(event,bound):
    """Explain the existing one timeless source-local slot eligibility."""
    if len(bound)!=1:
        return 'not_single'
    draft,bases=bound[0]
    if draft.get('event_time') is not None:
        return 'dated'
    if not bases or not all(b.get('event_id')==event.id and b.get('span') and b.get('meaning') for b in bases):
        return 'nonlocal_span'
    return 'checked'


def supports_native_checked_source_slot(event,bound):
    return checked_source_slot_admission(event,bound)=='checked'


class SourceDraftRevisionRequired(Exception):
    """Internal late-review handoff. Never crosses the leased source window."""
    def __init__(self, feedback):
        super().__init__('native checker rejected mechanically verified source text')
        self.feedback={'reason':feedback['reason'],'hint':feedback['hint']}


def native_checked_window_slot(worker,event,bound,claim):
    """One owned stock batch member; only approved native Main can propose."""
    from .capture_question_research import PreparedProcessing,QuestionResearch
    from .frozen_application_cycle import FrozenApplicationCycle
    from .frozen_craft_runner import NativeSession
    from .batch_attempt_diagnostics import boundary, checker_disposition
    from .model import ModelError
    from .thought_engine import ThoughtEngine
    from .thought_selection import ThoughtSelection
    boundary('native_slot_admission')
    queue=worker.queue
    if (not worker.capture_batch_id or len(bound)!=1 or queue.get_event(event.id)!=event
            or queue.store is not worker.engine.store or worker.engine.store._writing):
        raise ModelError('checked native Main requires one claimed window member')
    with queue.store.transaction() as db:
        _assert_repeat_lease(db,queue,claim)
        member=db.execute("""SELECT 1 FROM memory_capture_batch_members m
            JOIN memory_capture_batches b ON b.batch_id=m.batch_id
            WHERE m.batch_id=? AND m.event_id=? AND b.state='dispatching' AND b.session_id=?""",
            (worker.capture_batch_id,claim.job.event_id,event.session_id)).fetchone()
    if member is None or claim.job.event_id!=event.id:
        raise ModelError('checked native Main source member is not owned')
    draft,bases=bound[0]
    if draft.get('event_time') is not None:
        raise ModelError('checked native Main supports only timeless source slots')
    required=tuple(b for b in bases if b.get('event_id')==event.id and b.get('span') and b.get('meaning'))
    if not required or len(required)!=len(bases):
        raise ModelError('checked native Main requires exact evidence of this source member')
    boundary('native_snapshot')
    engine=worker.engine
    selection=ThoughtSelection(engine.thoughts,scope=event.scope,recorded_as_of=event.recorded_at,
        session_id=event.session_id,capture_bound=True,agent_bound=True,lexical_retrieval=engine.retrieval,
        source_time=True)
    scoped=ThoughtEngine(selection,engine.model,engine.candidates,retrieval=engine.retrieval)
    research=QuestionResearch(scoped,draft['text'],assertion=(draft,tuple(bases),required))
    research.offer([({'role':'source','text':b['meaning'],'whole_reference':True},b)
                    for b in required])
    research.seed_assertion_candidates()
    research.seal()
    envelope=research.envelope()
    catalog=catalog_from_research(research,envelope)
    with worker.capture_cycle(event.id) as cycle:
        if type(cycle) is not FrozenApplicationCycle or type(cycle._generator) is not NativeSession:
            raise ModelError('checked native Main requires the stock native capture cycle')
        cycle._envelope=envelope
        def propose(*,repair=None):
            boundary('native_main_wire')
            with _checked_phase('main_wire'):
                proposal=cycle._generator._sealed_assertion_propose(catalog,draft,repair=repair)
            with _checked_phase('main_contract'):
                if type(proposal) is not dict:
                    raise ModelError('unreadable native Main assertion choice')
                if proposal.get('action') not in ('new','repeat'):
                    raise ModelError('unsupported native Main assertion action')
            return proposal

        def check(proposal,feedback):
            boundary('native_checker_wire')
            with _checked_phase('post_main_binding'):
                if proposal['action']=='new':
                    return review_claimed_create(cycle,envelope,research,proposal,queue,claim,
                        _diagnose=True,_allow_verified_label=True,_feedback=feedback)
                return review_claimed_repeat(cycle,envelope,research,proposal,queue,claim,
                    _diagnose=True,_feedback=feedback,
                    _verified_draft=draft if draft.get('question') is not None else None)

        # The source Main has already proposed the independently verified draft and
        # its exact evidence. With no admitted prior and an identical unique set of
        # pins, there is no further semantic action/selection for a second Main call.
        expected=[_raw_pin(b) for b in required]
        admitted=[(event_id,start,end,text) for _,event_id,start,end,text in catalog._source]
        fixed_new=(not catalog._prior and len(set(expected))==len(expected)
                   and sorted(admitted)==sorted(expected))
        proposal=(dict(action='new',candidate=None,causes=[row[0] for row in catalog._source])
                  if fixed_new else propose())
        feedback=[]
        repair_feedback=[]
        approval=check(proposal,feedback.append)
        repair_allowed=(approval is None and feedback and current_research_catalog(research,envelope,catalog))
        if repair_allowed and fixed_new and ready(feedback[0]['mechanical']):
            # On this sealed catalog every legal new action has the verified exact
            # pins. With no prior, there is no distinct legal action to repair.
            boundary('native_source_draft_revision')
            checker_disposition('draft_revision_required')
            raise SourceDraftRevisionRequired(feedback[0])
        if repair_allowed:
            fixed=propose(repair={**feedback[0],'previous':deepcopy(proposal)})
            with _checked_phase('main_repair_unchanged'):
                # Reordering the same handles is not a different supported proposal.
                old_packet=project_assertion_check(catalog,proposal,draft)
                fixed_packet=project_assertion_check(catalog,fixed,draft)
                if fixed_packet==old_packet:
                    checker_disposition('repair_unchanged')
                    boundary('native_repair_unchanged')
                    raise ModelError('native Main repair did not change the admitted proposal')
            approval=check(fixed,repair_feedback.append)
        elif approval is None and feedback:
            checker_disposition('catalog_changed_before_repair')
        if approval is None:
            verdicts=feedback+repair_feedback
            if len(verdicts)==2 and ready(repair_feedback[-1]['mechanical']):
                from .batch_failure_reason import SemanticBatchRejection
                raise SemanticBatchRejection([v['reason'] for v in verdicts if ready(v['mechanical'])])
        if approval is None:
            boundary('native_missing_approval')
            return None
        boundary('native_slot_result')
        if type(approval) is _CreateApproval:
            return approval
        with _checked_phase('post_check_slot'):
            target=research.existing_answer(approval._target[0])
            if target.metadata.get('event_time') is not None or target.question is not None:
                raise ModelError('checked native Main repeat requires a timeless source prior')
            selected=tuple({'event_id':key,'span':{'start':start,'end':end},'meaning':text}
                           for key,start,end,text in approval._sources)
            plan=PreparedProcessing(research,{'event_id':event.id,'scope':event.scope},
                                    reused=target,repeated_sources=selected)
            return _WindowRepeatSlot(plan,approval)
