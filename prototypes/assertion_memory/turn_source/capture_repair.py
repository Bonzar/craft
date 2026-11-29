"""Persistent capture-repair protocol for an independently isolated launcher."""
import hashlib
import json
from threading import Lock

from .extractor import ContinuingSourceExtractor
from .offline_test_process import OfflineTestProcess
from .transport import StdioTransport

REASON_CODES = frozenset(('missing_supported_meaning','meaning_changed','unsupported_claim'))
MAX_INPUT_BYTES = 700_000


class RepairDenied(ValueError):
    pass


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

    def turn(self, value, schema, *, seal_on_draft=False):
        wire=self.transport
        if wire.process is not self.process or self.process.poll() is not None:
            raise RepairDenied('persistent process lost')
        text=_json(value)
        if len(text)>MAX_INPUT_BYTES:
            raise RepairDenied('capture input exceeds bound')
        turn=wire.call('turn/start',{'threadId':self.thread_id,'input':[{'type':'text','text':text.decode(),
                          'text_elements':[]}],'outputSchema':schema})['turn']['id']
        if type(turn) is not str or not turn or turn in self.turn_ids:
            raise RepairDenied('unexpected persistent turn identity')
        self.turn_ids.append(turn)
        final={}
        def observe(item):
            if item.get('type')!='agentMessage' or item.get('phase')!='final_answer':
                return
            if seal_on_draft:
                self.broker.seal()
            ident, raw=item.get('id'),item.get('text')
            if (type(ident) is not str or type(raw) is not str
                    or len(raw.encode())>MAX_INPUT_BYTES or ident in final and final[ident]!=raw):
                raise RepairDenied('invalid final item')
            final[ident]=raw
        for method,params in wire.events():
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
            if completed.get('id')!=turn or completed.get('status')!='completed':
                raise RepairDenied('provider outcome uncertain')
            for item in completed.get('items',[]):
                observe(item)
            if len(final)!=1 or wire.process is not self.process or self.process.poll() is not None:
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


def review_fixture(command, offline_launcher, *, records, instructions, schema, timeout=15):
    """Opt-in offline protocol seam; no live launcher, DB or fallback.

    Return an accepted immutable draft or raise. Caller may publish only after
    acceptance, in its existing whole-batch transaction.
    """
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
