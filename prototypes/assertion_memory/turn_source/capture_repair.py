"""Persistent capture-repair protocol for an independently isolated launcher."""
import hashlib
import json
from dataclasses import dataclass, replace
from threading import Lock

from .extractor import ContinuingSourceExtractor
from .transport import StdioTransport

REASON_CODES = frozenset(('missing_supported_meaning','meaning_changed','unsupported_claim'))
MAX_INPUT_BYTES = 700_000
MAX_FEEDBACK = 8
REPAIR_ACTIONS = frozenset(('drop_claim','narrow_claim','fix_wording'))
FEEDBACK_FIELDS = ('reason','action','source','record','option','draft','start','end')


class RepairDenied(ValueError):
    pass


class CaptureLocalRejected(RepairDenied):
    """A fresh local checker supplied a frozen, selected objection."""
    def __init__(self, feedback):
        super().__init__('selected local grounding objection')
        self.feedback = feedback


class RepairBudgetExceeded(RepairDenied):
    pass


class RepairUngroundedFeedback(RepairDenied):
    pass


class RepairProviderUncertain(RepairDenied):
    pass


class MatchedProviderTurnFailed(RepairProviderUncertain):
    """Initial construct failed on its accepted turn before any visible draft."""


def _provider_error_category(error):
    value = error.get('codexErrorInfo') if isinstance(error, dict) else None
    if isinstance(value, str):
        return value if value in {
            'contextWindowExceeded', 'sessionBudgetExceeded', 'usageLimitExceeded',
            'apiKeySpendLimitExceeded', 'projectSpendLimitExceeded', 'organizationSpendLimitExceeded',
            'rateLimitExceeded', 'flexUnavailable', 'serverOverloaded', 'modelNotFound',
            'policyCapacityUnavailable', 'cyberPolicy', 'bioPolicy', 'misalignmentPolicyViolation',
            'tooManyDenials', 'internalServerError', 'unauthorized', 'badRequest',
            'threadRollbackFailed', 'sandboxError', 'other', 'inferenceHookDenied',
        } else 'unclassified'
    if isinstance(value, dict) and len(value) == 1:
        for category in ('httpConnectionFailed', 'responseStreamConnectionFailed',
                         'responseStreamDisconnected', 'responseTooManyFailedAttempts'):
            if category in value:
                fields = value[category]
                code = fields.get('httpStatusCode') if isinstance(fields, dict) else None
                return (f'{category}:{code}' if type(code) is int and 100 <= code <= 599
                        else category)
    return 'unclassified'


class RepairForbiddenTool(RepairDenied):
    pass


class RepairInvalidReviewer(RepairDenied):
    pass


class RepairInvalidDraft(RepairDenied):
    pass


class RepairRegression(RepairDenied):
    pass


@dataclass(frozen=True)
class RepairLimits:
    per_thought: int=3

    def __post_init__(self):
        if type(self.per_thought) is not int or not 1<=self.per_thought<=3:
            raise ValueError('invalid per-thought capture repair ceiling')


def validate_feedback(value,snapshot,*,rejected,proposed):
    if (type(value) is not list or not 0<=len(value)<=MAX_FEEDBACK
            or rejected != bool(value)):
        raise RepairInvalidReviewer('semantic feedback not consistent with verdict')
    cases={case['source']:case['records'] for case in snapshot[1:]}
    result=[]
    for ref in value:
        if (type(ref) is not dict or set(ref)!=set(FEEDBACK_FIELDS)
                or type(ref['reason']) is not str or ref['reason'] not in REASON_CODES
                or type(ref['action']) is not str or ref['action'] not in REPAIR_ACTIONS
                or type(ref['source']) is not str or ref['source'] not in cases
                or any(type(ref[k]) is not int or ref[k]<0 for k in
                    ('record','option','draft','start','end'))):
            raise RepairUngroundedFeedback('feedback does not identify admitted evidence')
        records=cases[ref['source']]
        drafts=proposed[ref['source']]['thoughts']
        if (ref['record']>=len(records) or ref['option'] not in
                {f['option'] for f in records[ref['record']].get('fragments',())}
                or ref['draft']>=len(drafts)
                or type(drafts[ref['draft']].get('text')) is not str
                or not 0<=ref['start']<ref['end']<=len(drafts[ref['draft']]['text'])):
            raise RepairUngroundedFeedback('feedback span or fragment not in frozen capture and draft')
        result.append(tuple(ref[k] for k in FEEDBACK_FIELDS))
    if len(set(result))!=len(result):
        raise RepairInvalidReviewer('duplicate independent feedback reference')
    return tuple(sorted(result))


def checked_parts(drafts):
    return {(draft.source,_json(item)) for draft in drafts for item in _decode(draft.body)['thoughts']}



def checkpoint_drafts(events,drafts):
    result={}
    for event,draft in zip(events,drafts,strict=True):
        data=_decode(draft.body)
        if (type(data) is not dict or set(data)!={'thoughts','needs_detail'}
                or type(data['thoughts']) is not list or data['needs_detail'] is not None):
            raise RepairDenied('invalid draft checkpoint shape')
        for item in data['thoughts']:
            if (type(item) is not dict or set(item)!={'text','question','support_fragments'}
                    or type(item['text']) is not str
                    or item['question'] is not None and type(item['question']) is not str
                    or type(item['support_fragments']) is not list
                    or any(type(i) is not int or i<0 for i in item['support_fragments'])):
                raise RepairDenied('invalid draft checkpoint fields')
        result[event.id]=data['thoughts']
    return result


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      sort_keys=True, separators=(',', ':')).encode()


def _decode(text):
    def unique(items):
        value=dict(items)
        if len(items)!=len(value):
            raise RepairDenied('duplicate structured field')
        return value
    def bad_constant(_):
        raise RepairDenied('invalid structured number')
    return json.loads(text,object_pairs_hook=unique,parse_constant=bad_constant)


class ReadBroker:
    """The only advertised tool can return already frozen material while open."""
    def __init__(self, snapshot, *, allow_frozen_reads=False):
        self._snapshot = snapshot
        self._allow_frozen_reads = allow_frozen_reads
        self._sealed = False
        self._lock = Lock()
        self.denied = 0

    def seal(self):
        with self._lock:
            self._sealed = True

    def dispatch(self,message):
        rid=message.get('id')
        def reply(result):
            return {'jsonrpc':'2.0','id':rid,'result':result}
        def denied():
            self.denied+=1
            return {'jsonrpc':'2.0','id':rid,'error':{'code':-32602,'message':'Read is not authorized'}}
        with self._lock:
            if message.get('jsonrpc')!='2.0':
                return denied()
            method=message.get('method')
            if method=='initialize':
                return reply({'protocolVersion':'2025-03-26','capabilities':{'tools':{}},
                              'serverInfo':{'name':'frozen-capture','version':'1'}})
            if method=='notifications/initialized':
                return None
            if method in ('resources/list','resources/templates/list'):
                return reply({'resources' if method=='resources/list' else 'resourceTemplates':[]})
            if method=='tools/list':
                return reply({'tools':[] if self._sealed or not self._allow_frozen_reads else [
                    {'name':'frozen_capture','description':'Read the identical frozen capture.',
                     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}}]})
            if (method=='tools/call' and self._allow_frozen_reads and not self._sealed
                    and message.get('params')=={'name':'frozen_capture','arguments':{}}):
                return reply({'content':[{'type':'text','text':self._snapshot.decode()}]})
            return denied()


class Session:
    """One app-server process, one thread; never replaces a failing process."""
    def __init__(self, transport, broker, allowed):
        self.transport,self.broker,self.allowed = transport,broker,tuple(allowed)
        self.thread_id=None
        self.turn_ids=[]

    def __enter__(self):
        wire=self.transport
        try:
            wire.tools=list(self.allowed)
            wire.configure_mcp(self.broker.dispatch)
            self.process=wire.process
            wire.call('initialize',{'clientInfo':{'name':'assertion-memory-capture-repair','version':'1'},
                                     'capabilities':{'experimentalApi':True}})
            wire.notify('initialized',{})
            start=wire.call('thread/start',{'ephemeral':True,'sandbox':'read-only','approvalPolicy':'never',
                                             'environments':[],'cwd':wire.cwd})
            thread,sandbox=start['thread'],start.get('sandbox',{})
            if (thread.get('ephemeral') is not True or sandbox.get('type')!='readOnly'
                    or sandbox.get('networkAccess') is not False or type(thread.get('id')) is not str
                    or not thread['id']):
                raise RepairDenied('persistent sandbox is not proven')
            self.thread_id=thread['id']
            ContinuingSourceExtractor.check_registry(wire,self.thread_id,self.allowed)
            return self
        except BaseException:
            wire.close()
            raise

    def __exit__(self,*_):
        self.transport.close()

    def _connection_is_current(self):
        wire = self.transport
        if self.process is None:
            return wire.process is None and wire.is_open()
        return wire.process is self.process and self.process.poll() is None

    def turn(self, value, schema, *, seal_on_draft=False, error_counts=None,
             transport_observation=None, on_turn_started=None):
        wire=self.transport
        if not self._connection_is_current():
            raise RepairDenied('persistent process lost')
        text=_json(value)
        if len(text)>MAX_INPUT_BYTES:
            raise RepairDenied('capture input exceeds bound')
        turn=wire.call('turn/start',{'threadId':self.thread_id,'input':[{'type':'text','text':text.decode(),
                          'text_elements':[]}],'outputSchema':schema})['turn']['id']
        if type(turn) is not str or not turn or turn in self.turn_ids:
            raise RepairDenied('unexpected persistent turn identity')
        self.turn_ids.append(turn)
        if on_turn_started is not None:
            on_turn_started(turn)
        final={}
        draft_observed=False
        def is_final(item):
            return item.get('type')=='agentMessage' and item.get('phase')=='final_answer'

        def observe(item):
            if not is_final(item):
                return
            if seal_on_draft:
                self.broker.seal()
            ident, raw=item.get('id'),item.get('text')
            if (type(ident) is not str or type(raw) is not str
                    or len(raw.encode())>MAX_INPUT_BYTES or ident in final and final[ident]!=raw):
                raise RepairDenied('invalid final item')
            final[ident]=raw
        def count_error(source, error, will_retry):
            category, _, code = _provider_error_category(error).partition(':')
            detail_class = None
            if source == 'error' and category == 'responseStreamDisconnected' and will_retry is True:
                # The pinned upstream RequestTimeout variant has a fixed Display.
                # Stream(String) can carry provider text, so ignore its entire display namespace.
                detail_class = ('request_timeout' if error.get('additionalDetails') == 'request timed out'
                                else 'unknown')
            key = (source, category, int(code) if code else None,
                   will_retry if type(will_retry) is bool else None, detail_class)
            error_counts[key] = error_counts.get(key, 0) + 1

        for method,params in wire.events():
            if (transport_observation is not None and method == 'warning'
                    and params.get('threadId') == self.thread_id):
                message = params.get('message')
                if isinstance(message, str) and message.startswith(
                        'Falling back from WebSockets to HTTPS transport. '):
                    transport_observation['ws_to_https_observed'] = True
            if (error_counts is not None and method == 'error'
                    and params.get('threadId') == self.thread_id and params.get('turnId') == turn):
                count_error('error', params.get('error'), params.get('willRetry'))
            # Delta notifications do not identify the message phase. Treat even
            # unclassified matching text as possible draft output, not no-output.
            if (params.get('threadId')==self.thread_id and params.get('turnId')==turn
                    and (method=='item/agentMessage/delta' or
                         method=='item/started' and is_final(params.get('item',{})))):
                draft_observed=True
            if method not in ('item/completed','turn/completed'):
                continue
            if params.get('threadId')!=self.thread_id:
                raise RepairDenied('thread identity changed')
            if method=='item/completed':
                if params.get('turnId')!=turn:
                    raise RepairDenied('turn identity changed')
                observe(params['item'])
                continue
            completed=params['turn']
            if completed.get('id')!=turn:
                raise RepairProviderUncertain('provider completion turn identity mismatch')
            if error_counts is not None and completed.get('error') is not None:
                count_error('turn/completed', completed['error'], None)
            status = completed.get('status')
            if transport_observation is not None:
                transport_observation['terminal_status'] = (
                    status if status in ('completed','failed','interrupted') else 'unknown')
                transport_observation['terminal_category'] = _provider_error_category(completed.get('error'))
            if status != 'completed':
                reason = {'failed':'provider turn failed', 'interrupted':'provider turn interrupted'}
                retryable_construct = (
                    status=='failed' and isinstance(value,dict) and value.get('operation')=='construct'
                    and not draft_observed and not final
                    and not any(is_final(item) for item in completed.get('items', [])))
                error_type = MatchedProviderTurnFailed if retryable_construct else RepairProviderUncertain
                error = error_type(reason.get(status, 'provider completion status unexpected')
                                   if isinstance(status,str) else 'provider completion status unexpected')
                error.provider_category = _provider_error_category(completed.get('error'))
                raise error
            for item in completed.get('items',[]):
                observe(item)
            if len(final)!=1 or not self._connection_is_current():
                raise RepairDenied('unsettled single final result')
            return _json(_decode(next(iter(final.values()))))
        raise RepairDenied('provider completion missing')


VERDICT_SCHEMA={'type':'object','properties':{
    'verdict':{'type':'string','enum':['accept','reject']},
    'reason':{'type':['string','null'],'enum':[None,*sorted(REASON_CODES)]}},
    'required':['verdict','reason'],'additionalProperties':False}


def verdict(raw):
    value=_decode(raw)
    if type(value) is not dict or set(value)!={'verdict','reason'}:
        raise RepairDenied('invalid independent verdict')
    if value['verdict']=='accept' and value['reason'] is None:
        return None
    if value['verdict']=='reject' and type(value['reason']) is str and value['reason'] in REASON_CODES:
        return value['reason']
    raise RepairDenied('invalid independent verdict')


def review_fixture(command, offline_launcher, *, records, instructions, schema, timeout=None):
    """Opt-in offline protocol seam; no live launcher, DB or fallback.

    Return an accepted immutable draft or raise. Caller may publish only after
    acceptance, in its existing whole-batch transaction.
    """
    from .offline_test_process import OfflineTestProcess

    if type(offline_launcher) is not OfflineTestProcess:
        raise RepairDenied('independently isolated launcher not available')
    snapshot=_json(records)
    if len(snapshot)>MAX_INPUT_BYTES:
        raise RepairDenied('capture snapshot exceeds bound')
    digest=hashlib.sha256(snapshot).hexdigest()
    generator_broker=ReadBroker(snapshot,allow_frozen_reads=True)
    def transport():
        return StdioTransport(command,timeout=timeout,allow_spawn=True,
                              offline_test_process=offline_launcher)
    with Session(transport(),generator_broker,('frozen_capture',)) as generator:
        draft=generator.turn({'operation':'construct','instructions':instructions,
                              'snapshot':_decode(snapshot),'snapshot_digest':digest},schema,
                             seal_on_draft=True)
        generator_broker.seal()
        def check(value):
            # A fresh independent verifier does not inherit earlier drafts or verdicts.
            with Session(transport(),ReadBroker(snapshot),()) as reviewer:
                if generator.process.pid==reviewer.process.pid or generator.thread_id==reviewer.thread_id:
                    raise RepairDenied('verifier is not independent')
                return verdict(reviewer.turn({'operation':'review','snapshot':_decode(snapshot),
                    'snapshot_digest':digest,'draft':_decode(value)},VERDICT_SCHEMA))
        reason=check(draft)
        if reason is None:
            return draft
        fixed=generator.turn({'operation':'repair','reason':reason,'snapshot_digest':digest},schema)
        if check(fixed) is not None:
            raise RepairDenied('bounded repair did not pass independent verification')
        return fixed


class OfflineCapturePipeline:
    """Explicit test-only injection; not a production provider or config flag."""
    def __init__(self, command, *, transport_timeout=None, limits=None):
        self._command=tuple(command)
        self._transport_timeout=transport_timeout
        self.limits=RepairLimits() if limits is None else limits
        if type(self.limits) is not RepairLimits:
            raise ValueError('unrecognized capture limits')
        self._calls=0
        self._generator=None
        self._snapshot=None
        self._schema=None
        self._instructions=None
        self._digest=None
        self._proposal=None
        self._rounds=0
        self._slots={}
        self._repairs={}
        self._protected=set()
        self._excluded={}
        self._selected={}
        self._seen_objections=set()
        self.duplicate_objections=0

    def __enter__(self):
        if self._snapshot is not None:
            raise RepairDenied('not reusable across batches')
        return self

    def __exit__(self,*_):
        self.close_for_checkpoint()

    def _wire(self):
        from .offline_test_process import OfflineTestProcess

        return StdioTransport(self._command,timeout=self._transport_timeout,allow_spawn=True,
                              offline_test_process=OfflineTestProcess())

    def _call(self, session, value, schema, *, seal=False):
        self._calls+=1
        try:
            result=session.turn(value,schema,seal_on_draft=seal)
        except TimeoutError as exc:
            raise RepairProviderUncertain('native turn timed out without completion') from exc
        except (EOFError,OSError,RuntimeError) as exc:
            raise RepairProviderUncertain('native turn ended without completion') from exc
        except (ValueError,KeyError,TypeError) as exc:
            if isinstance(exc,RepairDenied):
                raise
            invalid=RepairInvalidDraft if session is self._generator else RepairInvalidReviewer
            raise invalid('native output did not match the sealed protocol') from exc
        if session.broker.denied:
            raise RepairForbiddenTool('sealed participant requested a forbidden read')
        return result

    def close_for_checkpoint(self):
        if self._generator is not None:
            self._generator.__exit__()
            self._generator=None

    def finish(self):
        if self._generator is None:
            raise RepairDenied('generator no longer available at commit gate')
        broker=self._generator.broker
        self.close_for_checkpoint()
        if broker.denied:
            raise RepairForbiddenTool('generator requested a forbidden read before commit')

    def construct(self, request):
        if self._snapshot is not None or request.task!='Construct thoughts for multiple source messages':
            raise RepairDenied('expected one initial batch construct')
        self._snapshot=_json(request.records)
        self._schema=_json(request.response_schema)
        self._instructions=request.instructions
        self._digest=hashlib.sha256(self._snapshot).hexdigest()
        broker=ReadBroker(self._snapshot,allow_frozen_reads=True)
        self._generator=Session(self._wire(),broker,('frozen_capture',)).__enter__()
        value=self._call(self._generator,{'operation':'construct','instructions':request.instructions,
             'snapshot':_decode(self._snapshot),'snapshot_digest':self._digest},
             _decode(self._schema),seal=True)
        self._proposal=_decode(value)
        if type(self._proposal) is not dict or set(self._proposal)!=set(_decode(self._schema)['properties']):
            raise RepairInvalidDraft('invalid sealed initial source membership')
        for name,source in self._proposal.items():
            if type(source) is not dict or type(source.get('thoughts')) is not list:
                raise RepairInvalidDraft('invalid sealed initial draft list')
            self._slots[name]=[(name,i) for i in range(len(source['thoughts']))]
        self._repairs={slot:0 for group in self._slots.values() for slot in group}
        return value.decode()

    def protect(self, accepted):
        approved=checked_parts((accepted,))
        name=accepted.source
        qualifying={slot for slot,item in zip(self._slots[name],self._proposal[name]['thoughts'],strict=True)
                    if (name,_json(item)) in approved}
        if not qualifying and approved:
            raise RepairRegression('independently approved part is outside stable slots')
        self._protected.update(qualifying)

    def admit_local_selection(self, selected):
        """Bind the selected proposal before any local reviewer runs."""
        mapping = {}
        excluded = {}
        for part in selected:
            name = part.source
            original = self._proposal[name]['thoughts']
            signatures = [_json(item) for item in original]
            retained = [_json(item) for item in _decode(part.body)['thoughts']]
            if len(signatures)!=len(set(signatures)):
                raise RepairUngroundedFeedback('ambiguous duplicate local slots')
            positions = {signature:i for i,signature in enumerate(signatures)}
            try:
                indices = tuple(positions[item] for item in retained)
            except KeyError as error:
                raise RepairUngroundedFeedback('local selection changed draft') from error
            if tuple(sorted(set(indices)))!=indices:
                raise RepairUngroundedFeedback('local selection reordered or repeated slots')
            mapping[name] = indices
            for i, signature in enumerate(signatures):
                if i not in indices:
                    slot = self._slots[name][i]
                    if slot in self._protected:
                        raise RepairRegression('package discarded protected draft')
                    excluded[slot] = signature
        if set(mapping)!=set(self._proposal):
            raise RepairUngroundedFeedback('local selection changed sources')
        self._selected = mapping
        self._excluded.update(excluded)

    def repair(self, request, *, feedback, preserve_selected=False):
        if (self._generator is None
                or request.task!='Construct thoughts for multiple source messages'
                or request.instructions!=self._instructions
                or _json(request.records)!=self._snapshot
                or _json(request.response_schema)!=self._schema):
            raise RepairDenied('repair input differs from admitted capture')
        typed=[dict(zip(FEEDBACK_FIELDS,entry,strict=True)) for entry in feedback]
        validate_feedback(typed,_decode(self._snapshot),rejected=True,proposed=self._proposal)
        actions={}
        admitted=[]
        for ref in typed:
            slot=self._slots[ref['source']][ref['draft']]
            if slot in self._protected or slot in self._excluded:
                raise RepairInvalidReviewer('reviewer targeted an already approved draft')
            if self._repairs[slot]>=self.limits.per_thought:
                continue
            if actions.setdefault(slot,ref['action'])!=ref['action']:
                raise RepairInvalidReviewer('conflicting actions for same stable draft')
            item=self._proposal[ref['source']]['thoughts'][ref['draft']]
            fingerprint=(slot,_json(item),_json(ref))
            if fingerprint in self._seen_objections:
                self.duplicate_objections+=1
            self._seen_objections.add(fingerprint)
            admitted.append({**ref,'slot':slot[1]})
        if not admitted:
            raise RepairBudgetExceeded('no objected draft has repairs remaining')
        for slot in actions:
            self._repairs[slot]+=1
        self._rounds+=1
        excluded=[{'source':name,'draft':index,'slot':slot[1]}
                  for name,slots in self._slots.items() for index,slot in enumerate(slots)
                  if slot in self._excluded]
        operation={'operation':'repair','feedback':admitted,'snapshot_digest':self._digest}
        if excluded:
            operation['excluded_slots']=excluded
        value=self._call(self._generator,operation,_decode(self._schema))
        proposal=_decode(value)
        if type(proposal) is not dict or set(proposal)!=set(self._proposal):
            raise RepairRegression('repair changed source membership')
        next_slots={}
        for name,slots in self._slots.items():
            old=self._proposal[name]
            new=proposal[name]
            if (type(new) is not dict or set(new)!=set(old) or
                    new.get('needs_detail')!=old.get('needs_detail') or type(new.get('thoughts')) is not list):
                raise RepairRegression('repair changed untargeted source envelope')
            kept=[(slot,item) for slot,item in zip(slots,old['thoughts'],strict=True)
                  if actions.get(slot)!='drop_claim' and slot not in self._excluded]
            if len(kept)!=len(new['thoughts']):
                raise RepairRegression('repair changed stable draft membership')
            for (slot,prior),candidate in zip(kept,new['thoughts'],strict=True):
                if any(dead[0]==name and old_signature==_json(candidate)
                       for dead,old_signature in self._excluded.items()):
                    raise RepairRegression('repair resurrected excluded content')
                if (preserve_selected and slot in actions and
                        (type(candidate) is not dict or candidate.get('support_fragments')!=prior['support_fragments'])):
                    raise RepairRegression('local repair changed selected original grounds')
                if slot not in actions and prior!=candidate:
                    raise RepairRegression('repair changed a non-targeted draft')
            next_slots[name]=[slot for slot,_ in kept]
        self._slots=next_slots
        self._proposal=proposal
        return value.decode()

    def _verify_projection(self, request, *, expected_source=None):
        snapshot=_decode(self._snapshot)
        if request.task=='Verify source thought batch':
            projected=[request.records[0],*[
                {k:v for k,v in row.items() if k!='proposed_thoughts'}
                for row in request.records[1:]]]
            if _json(projected)!=self._snapshot:
                raise RepairDenied('batch verifier evidence differs from frozen capture')
            return
        def normalize(row,text=None):
            fragments=tuple((f['option'],f['text'] if text is None else text[f['text_index']])
                            for f in row['fragments'])
            return (row['role'],_json(row['origin']),frozenset(fragments))
        observed=[]
        for row in request.records:
            if row.get('role')=='draft':
                if not set(row)<={'role','text','question','draft','support_fragments','origin'}:
                    raise RepairDenied('unrecognized draft fields in sealed verification')
                continue
            if (row.get('role') not in ('source','context') or set(row)!={'role','origin','fragments'}
                    or any(not set(f)<={'option','text','selected_for_grounding','selected_by'}
                           for f in row['fragments'])):
                raise RepairDenied('verifier requested unsealed evidence')
            observed.append(normalize(row))
        if not any(role=='source' for role,_,_ in observed):
            raise RepairDenied('verifier omitted sealed primary evidence')
        for case in snapshot[1:]:
            if expected_source is not None and case['source']!=expected_source:
                continue
            offered=[normalize(row,snapshot[0]['fragment_texts']) for row in case['records']]
            if all(any(role==orole and origin==oorigin and shards<=oshards
                       for orole,oorigin,oshards in offered)
                   for role,origin,shards in observed):
                return
        raise RepairDenied('source-local verifier evidence differs from frozen capture')

    def verify_local(self, request, source):
        if request.task != 'Verify thought':
            raise RepairDenied('local grounding review requires Verify thought')
        snapshot = _decode(self._snapshot)
        case = next((item for item in snapshot[1:] if item['source']==source), None)
        if case is None:
            raise RepairDenied('local grounding source is not frozen')
        self._verify_projection(request, expected_source=source)
        local = [item for item in request.records if item.get('role')=='draft']
        original = self._proposal[source]['thoughts']
        indices = self._selected.get(source, ())
        proposal = [original[i] for i in indices]
        if not local or len(local)!=len(proposal) or any(
            any(row.get(k)!=draft[k] for k in ('text','question','support_fragments'))
            for row,draft in zip(local,proposal,strict=True)):
            raise RepairUngroundedFeedback('local draft projection differs from frozen slots')
        fields = {'reason':{'type':'string','enum':['meaning_changed','unsupported_claim']},
                  'action':{'type':'string','enum':sorted(REPAIR_ACTIONS)},
                  **{k:{'type':'integer','minimum':0}
                     for k in ('record','option','draft','start','end')}}
        obj = request.response_schema
        schema = {**obj,'properties':{**obj['properties'],'local_feedback':{
            'type':'array','maxItems':MAX_FEEDBACK,'items':{'type':'object',
            'properties':fields,'required':list(fields),'additionalProperties':False}}},
            'required':[*obj['required'],'local_feedback']}
        response = _decode(self.verify(replace(request,response_schema=schema,
            instructions=request.instructions + (
                ' In local_feedback identify only an asserted grounding discrepancy against '
                'selected original evidence, not package completeness. Use the local draft '
                'index and exact character span, zero-based original record and selected '
                'fragment option. If not certain, return an empty list; that does not accept '
                'the draft. Do not include feedback on accept or drill.'))))
        if set(response)!=set(schema['required']):
            raise RepairInvalidReviewer('invalid local verifier feedback envelope')
        raw = response.pop('local_feedback')
        if type(raw) is not list or len(raw)>MAX_FEEDBACK:
            raise RepairInvalidReviewer('invalid local objection count')
        if not raw:
            return _json(response).decode()
        if (response['verdict']!='reject' or not isinstance(response['text'],str)
                or not response['text'].strip() or response.get('missing_meaning') is not None
                or any(type(item) is not dict or set(item)!=set(fields) for item in raw)):
            raise RepairInvalidReviewer('only rejected local grounds permit repair')
        typed = validate_feedback([{**item,'source':source} for item in raw
            if type(item) is dict], [snapshot[0],case], rejected=True,
            proposed={source:{'thoughts':proposal}})
        if len(typed)!=len(raw):
            raise RepairInvalidReviewer('malformed local objection')
        rejected = response.get('rejected_drafts')
        if rejected is not None and {p[5] for p in typed}!={x['draft'] for x in rejected}:
            raise RepairInvalidReviewer('local objections do not match rejected drafts')
        if any(p[0] not in ('meaning_changed','unsupported_claim')
               or p[4] not in proposal[p[5]]['support_fragments']
               or case['records'][p[3]]['role']!='source' for p in typed):
            raise RepairUngroundedFeedback('local objection lacks selected original ground')
        raise CaptureLocalRejected(tuple((*p[:5],indices[p[5]],*p[6:]) for p in typed))

    def verify(self, request):
        if self._generator is None or request.task not in ('Verify source thought batch','Verify thought'):
            raise RepairDenied('unexpected capture review task')
        self._verify_projection(request)
        with Session(self._wire(),ReadBroker(self._snapshot),()) as checker:
            if checker.process.pid==self._generator.process.pid or checker.thread_id==self._generator.thread_id:
                raise RepairDenied('verifier is not independent')
            try:
                result=self._call(checker,{'operation':'pipeline_review','task':request.task,
                    'instructions':request.instructions,'records':request.records,
                    'snapshot_digest':self._digest},request.response_schema).decode()
                verdict=_decode(result)
                if type(verdict) is not dict or verdict.get('verdict') not in ('accept','reject'):
                    raise RepairInvalidReviewer('sealed verifier returned no supported verdict')
                return result
            except (ValueError,TypeError,AttributeError) as exc:
                if isinstance(exc,RepairDenied):
                    raise
                raise RepairInvalidReviewer('sealed verifier returned invalid output') from exc
