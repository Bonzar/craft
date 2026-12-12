"""Opt-in method boundary for one native Base / App Server WebSocket session."""
import asyncio
from collections import deque
from contextvars import ContextVar
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys
import time

from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve
from websockets.exceptions import ConnectionClosed, InvalidHandshake, ProtocolError

MAX_FRAME = 1_048_576
VERSION = '0.172.0-alpha.2'
MODEL = 'gpt-6.2-sol'
CONFIG = {
    'model_reasoning_effort': 'low', 'web_search': 'disabled', 'project_doc_max_bytes': 0,
    **dict.fromkeys(('agents.enabled', 'features.shell_tool', 'features.hooks',
        'features.plugins', 'features.apps', 'features.unified_exec', 'features.code_mode',
        'features.multi_agent', 'features.default_mode_request_user_input'), False),
}
TOOLS = [
    {'type':'function', 'name':'frozen_capture', 'description':'Read admitted frozen capture context.',
     'inputSchema':{'type':'object','properties':{
        'action':{'enum':['search','thought','links','source']},
        'query':{'type':'string'},'id':{'type':'string'},
        'event_date':{'type':'string','description':'Exact event calendar date (YYYY-MM-DD) for thought search'}},
        'additionalProperties':False}},
    {'type':'function','name':'frozen_validate',
     'description':'Check draft shape and already disclosed reference IDs; no new facts or writes.',
     'inputSchema':{'type':'object','properties':{'proposal':{'type':'object'}},
        'required':['proposal'],'additionalProperties':False}},
]
INIT = {'clientInfo': {'name':'craft-base','version':'1'}, 'capabilities':{'experimentalApi':True}}
ID = re.compile(r'[A-Za-z0-9_.:-]{1,160}\Z')

class Denied(ValueError):
    """Never include request frames, upstream payload or paths in errors."""

class UpstreamRejected(Denied):
    """A matched native response explicitly rejected the request."""

def require(x):
    if not x:
        raise Denied('native method scope rejected')

def bounded_id(x):
    return type(x) is str and ID.fullmatch(x) is not None

def call_id(x):
    return (type(x) is int and 0 <= x <= 2**53-1) or bounded_id(x)

def pairs(items):
    obj = dict(items)
    require(len(obj) == len(items))
    return obj

def bad_number(_):
    raise Denied('invalid JSON number')

def encode(obj):
    out = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',',':'))
    require(len(out.encode()) <= MAX_FRAME)
    return out

def decode(raw):
    require(type(raw) is str and len(raw.encode()) <= MAX_FRAME)
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=bad_number)
    require(type(value) is dict and value.get('jsonrpc','2.0') == '2.0')
    return value

def same(a,b):
    # JSON booleans are not interchangeable with numeric values.
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(b, sort_keys=True, allow_nan=False)

def message(method, params, **fields):
    return {'jsonrpc':'2.0','method':method,'params':params,**fields}

def result(ident, obj):
    return {'jsonrpc':'2.0','id':ident,'result':obj}

_DEADLINE_WAIT = ContextVar('native_gate_deadline_wait', default=None)
_IDLE_TIMER = ContextVar('native_gate_idle_timer', default=None)
_REQUEST_WAIT = {
    'initialize': 'initialize_response',
    'thread/start': 'thread_start_response',
    'mcpServerStatus/list': 'mcp_status_response',
    'turn/start': 'turn_start_response',
}
_DEADLINE_REASONS = frozenset((*_REQUEST_WAIT.values(), 'upstream_not_ready',
    'upstream_closing', 'client_initialized', 'tool_callback', 'turn_completion', 'idle'))


def _deadline_waiting_for(gate):
    if gate.request is not None:
        return _REQUEST_WAIT[gate.request[1]]
    if gate.callback:
        return 'tool_callback'
    if gate.turn is not None:
        return 'turn_completion'
    if gate.phase == 'init-reply':
        return 'client_initialized'
    return 'idle'

class Gate:
    def __init__(self, workdir):
        self.workdir = workdir
        self.phase = 'new'
        self.request = None
        self.last_id = 0
        self.thread = self.turn = None
        self.turn_ids = set()
        self.callback = {}
        self.calls = set()
        self.callback_ids = set()
        self.tools = False

    def client(self, frame):
        f = decode(frame)
        if 'method' not in f:
            require(set(f) == {'jsonrpc','id','result'} and call_id(f['id']))
            r = f['result']; ident = f['id']
            require(self.turn is not None and ident in self.callback and type(r) is dict and
                    set(r)=={'success','contentItems'} and type(r['success']) is bool)
            items = r['contentItems']
            require(type(items) is list and len(items)==1 and type(items[0]) is dict and
                    set(items[0])=={'type','text'} and items[0]['type']=='inputText' and
                    type(items[0]['text']) is str)
            del self.callback[ident]
            return encode(result(ident, r))

        m, p = f['method'], f.get('params')
        require(type(m) is str and type(p) is dict and self.request is None)
        if m=='initialized':
            require(set(f)=={'jsonrpc','method','params'} and self.phase=='init-reply' and not p)
            self.phase='initialized'
            return encode(message(m, {}))

        require(set(f)=={'jsonrpc','id','method','params'} and type(f['id']) is int and
                self.last_id < f['id'] <= 2**53-1)
        if m=='initialize':
            require(self.phase=='new' and same(p, INIT))
        elif m=='thread/start':
            require(self.phase=='initialized' and type(p.get('baseInstructions')) is str and
                    0 < len(p['baseInstructions']) <= 8192)
            self.tools='dynamicTools' in p
            fixed={'ephemeral':True,'sandbox':'read-only','approvalPolicy':'never',
                   'environments':[],'runtimeWorkspaceRoots':[], 'cwd':self.workdir,
                   'model':MODEL,'modelProvider':'openai','allowProviderModelFallback':False,'config':CONFIG}
            if self.tools:
                fixed['dynamicTools']=TOOLS
            require(same({k:v for k,v in p.items() if k!='baseInstructions'}, fixed))
        elif m=='mcpServerStatus/list':
            require(self.phase=='thread' and same(p, {'threadId':self.thread,'limit':1,'detail':'toolsAndAuthOnly'}))
        elif m=='turn/start':
            require(self.phase=='ready' and self.turn is None and len(self.turn_ids)<128 and
                    set(p)=={'threadId','input','outputSchema'} and p['threadId']==self.thread and
                    type(p['outputSchema']) is dict and p['outputSchema'].get('type')=='object')
            box=p['input']
            require(type(box) is list and len(box)==1 and type(box[0]) is dict and
                    set(box[0])=={'type','text','text_elements'} and box[0]['type']=='text' and
                    type(box[0]['text']) is str and box[0]['text_elements']==[])
            self.calls.clear()
            self.callback_ids.clear()
        else:
            raise Denied('native method scope rejected')
        self.request=(f['id'],m)
        self.last_id=f['id']
        return encode(message(m,p,id=f['id']))

    def server(self, frame):
        f=decode(frame)
        if 'method' not in f:
            require(self.request is not None and type(f.get('id')) is int and f['id']==self.request[0]
                    and not (set(f)-{'jsonrpc','id','result','error'}) and
                    ('result' in f) != ('error' in f))
            ident, m=self.request
            self.request=None
            if 'error' in f:
                raise UpstreamRejected('native upstream rejected request')
            r=f['result']
            require(type(r) is dict)
            if m=='initialize':
                require(type(r.get('userAgent')) is str and re.search(
                    r'(?<![\w.-])'+re.escape(VERSION)+r'(?![\w.-])', r['userAgent']))
                self.phase='init-reply'
                r={'userAgent':f'codex/{VERSION}'}
            elif m=='thread/start':
                thread=r.get('thread')
                require(type(thread) is dict and bounded_id(thread.get('id')) and thread.get('ephemeral') is True)
                fixed={'sandbox':{'type':'readOnly','networkAccess':False},'approvalPolicy':'never',
                       'model':MODEL,'modelProvider':'openai','reasoningEffort':'low',
                       'instructionSources':[],'cwd':self.workdir}
                for k,v in fixed.items():
                    actual=r.get(k)
                    if k=='sandbox':
                        require(type(actual) is dict)
                        actual={field:actual.get(field) for field in v}
                    require(same(actual,v))
                self.thread=thread['id']
                r={**fixed,'thread':{'id':self.thread,'ephemeral':True}}
                self.phase='thread'
            elif m=='mcpServerStatus/list':
                require(r.get('data')==[] and r.get('nextCursor') is None)
                self.phase='ready'
                r={'data':[],'nextCursor':None}
            else:
                require(type(r.get('turn')) is dict)
                turn=r['turn'].get('id')
                require(bounded_id(turn) and turn not in self.turn_ids)
                self.turn=turn
                self.turn_ids.add(turn)
                r={'turn':{'id':turn}}
            return encode(result(ident,r))

        m,p=f['method'],f.get('params')
        require(type(m) is str and type(p) is dict)
        if 'id' in f:
            require(m=='item/tool/call' and self.tools and self.turn is not None and
                    p.get('threadId')==self.thread and p.get('turnId')==self.turn and
                    not (set(p)-{'threadId','turnId','namespace','tool','callId','arguments'}) and
                    p.get('namespace') is None and p.get('tool') in ('frozen_capture','frozen_validate') and
                    bounded_id(p.get('callId')) and p['callId'] not in self.calls and len(self.calls)<64 and
                    call_id(f['id']) and f['id'] not in self.callback_ids)
            a=p.get('arguments')
            require(type(a) is dict)
            if p['tool']=='frozen_validate':
                require(set(a)=={'proposal'} and type(a['proposal']) is dict)
            else:
                require(not (set(a)-{'action','query','id','event_date'}) and
                        a.get('action') in ('search','thought','links','source') and
                        all(type(v) is str for v in a.values()))
            self.calls.add(p['callId'])
            self.callback_ids.add(f['id'])
            self.callback[f['id']]=p['callId']
            return encode(message(m,p,id=f['id']))

        # Never relay global/control notifications, even if interleaved.
        if m not in ('item/started','item/completed','item/agentMessage/delta','turn/completed'):
            return None
        require(self.turn is not None and p.get('threadId')==self.thread)
        scoped={'threadId':self.thread}
        if m=='turn/completed':
            t=p.get('turn')
            require(type(t) is dict and t.get('id')==self.turn and not self.callback and
                    t.get('status') in ('completed','failed','interrupted') and type(t.get('items')) is list)
            items=[item for raw in t['items'] if (item:=self._agent_item(raw)) is not None]
            scoped['turn']={'id':self.turn,'status':t['status'],'items':items,
                            'error':None if t.get('error') is None else {}}
            self.turn=None
        else:
            require(p.get('turnId')==self.turn)
            scoped['turnId']=self.turn
            if m=='item/agentMessage/delta':
                # Base uses deltas solely as an observation that a draft exists.
                return encode(message(m,scoped))
            item=self._agent_item(p.get('item'))
            if item is None:
                return None
            scoped['item']=item
        return encode(message(m,scoped))

    @staticmethod
    def _agent_item(item):
        require(type(item) is dict)
        if item.get('type')!='agentMessage' or item.get('phase')!='final_answer':
            return None
        require(bounded_id(item.get('id')) and type(item.get('text')) is str)
        return {k:item[k] for k in ('type','phase','id','text')}

def restricted_upstream(raw):
    p=Path(raw)
    require(p.is_absolute())
    p=p.resolve(strict=True)
    parent=p.parent.lstat()
    s=p.lstat()
    require(parent.st_uid==s.st_uid==os.geteuid() and stat.S_ISDIR(parent.st_mode) and
            stat.S_ISSOCK(s.st_mode) and stat.S_IMODE(parent.st_mode)==0o700 and stat.S_IMODE(s.st_mode)==0o600)
    return str(p), (s.st_dev,s.st_ino)

# Do not derive any emitted field from a frame, path, identifier or exception text.
_DIRECTIONS = frozenset(('base_to_native', 'native_to_base', 'session'))
_FAILURES = {
    'receive': frozenset(('transport', 'disconnect', 'protocol', 'unexpected_eof')),
    'decode_or_policy': frozenset(('encoding', 'policy', 'upstream_rejected', 'internal')),
    'send': frozenset(('transport', 'disconnect', 'protocol')),
    'upstream_admission': frozenset(('policy', 'transport', 'internal')),
    'upstream_connect': frozenset(('transport', 'disconnect', 'protocol', 'internal')),
    'session': frozenset(('internal', 'deadline', 'cancelled')),
}

_reported_at = {}

def _report(direction, stage, failure, *, waiting_for=None):
    if direction not in _DIRECTIONS or failure not in _FAILURES.get(stage, ()):
        return
    # Bound repeated messages per finite classification; the first occurrence
    # of another classification isn't suppressed by a noisy peer.
    key = direction, stage, failure
    window = _reported_at.setdefault(key, deque(maxlen=2))
    now = time.monotonic()
    while window and now - window[0] >= 60:
        window.popleft()
    if len(window) == window.maxlen:
        return
    window.append(now)
    try:
        print(json.dumps({'event':'native_gate_failure', 'direction':direction,
                          'stage':stage, 'failure':failure,
                          **({'waiting_for':waiting_for}
                             if failure=='deadline' and waiting_for in _DEADLINE_REASONS else {})},
                         separators=(',',':')),
              file=sys.stderr, flush=True)
    except (OSError, ValueError):
        # Reporting cannot affect the gate decision (e.g. a closed stderr).
        pass

def _transport_class(error):
    if isinstance(error, ConnectionClosed):
        return 'disconnect'
    if isinstance(error, (InvalidHandshake, ProtocolError)):
        return 'protocol'
    return 'transport'

async def _relay(src, dst, policy, direction, *, work_pending=None):
    iterator = aiter(src)
    while True:
        try:
            raw = await anext(iterator)
        except StopAsyncIteration:
            if work_pending is not None and work_pending():
                # Preserve the original normal close on EOF, but record the
                # loss of an admitted request or turn.
                _report(direction, 'receive', 'unexpected_eof')
            return None
        except Exception as error:
            return (direction, 'receive', _transport_class(error))
        try:
            forwarded = policy(raw)
        except (json.JSONDecodeError, UnicodeError):
            return (direction, 'decode_or_policy', 'encoding')
        except UpstreamRejected:
            return (direction, 'decode_or_policy', 'upstream_rejected')
        except Denied:
            return (direction, 'decode_or_policy', 'policy' if type(raw) is str else 'encoding')
        except Exception:
            return (direction, 'decode_or_policy', 'internal')
        if forwarded is not None:
            try:
                await dst.send(forwarded)
            except Exception as error:
                return (direction, 'send', _transport_class(error))

async def handler(client, upstream, workdir):
    stage = 'upstream_admission'
    wait = _DEADLINE_WAIT.get()
    timer_config = _IDLE_TIMER.get()
    try:
        gate=Gate(workdir)
        path, identity=restricted_upstream(upstream)
        sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        sock.setblocking(False)
        try:
            stage = 'upstream_connect'
            await asyncio.wait_for(asyncio.get_running_loop().sock_connect(sock,path), 5)
            stage = 'upstream_admission'
            if sys.platform.startswith('linux'):
                _,uid,_=struct.unpack('3i',sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
                require(uid==os.geteuid())
            require(restricted_upstream(upstream)==(path,identity))
        except BaseException:
            sock.close()
            raise
        stage = 'upstream_connect'
        async with unix_connect(sock=sock,uri='ws://localhost',
            proxy=None,open_timeout=5,close_timeout=1,compression=None,max_size=MAX_FRAME,max_queue=4) as provider:
            stage = 'session'
            def from_provider(raw):
                was_active = gate.turn is not None
                accepted = gate.server(raw)
                active = gate.turn is not None
                if timer_config is not None and was_active != active:
                    timer, idle_seconds = timer_config
                    if not timer.expired():
                        # Only an admitted start ACK suspends the idle timer.
                        # Verified terminal completion gives the session a new idle window.
                        timer.reschedule(None if active else
                                         asyncio.get_running_loop().time() + idle_seconds)
                return accepted

            tasks=(asyncio.create_task(_relay(client,provider,gate.client,'base_to_native')),
                   asyncio.create_task(_relay(provider,client,from_provider,'native_to_base',
                       work_pending=lambda: gate.request is not None or gate.turn is not None)))
            try:
                await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                if wait is not None:
                    # Record before cancelling relays, while the session's last admitted
                    # state is still current. Do not read stale state during teardown.
                    wait[0] = 'upstream_closing' if any(t.done() for t in tasks) else _deadline_waiting_for(gate)
                raise
            else:
                if timer_config is not None:
                    timer, idle_seconds = timer_config
                    if not timer.expired() and timer.when() is None:
                        timer.reschedule(asyncio.get_running_loop().time() + idle_seconds)
                if wait is not None:
                    wait[0] = 'upstream_closing'
            finally:
                for t in tasks:
                    t.cancel()
                outcomes=await asyncio.gather(*tasks,return_exceptions=True)
            failures = []
            for outcome in outcomes:
                if isinstance(outcome, tuple):
                    failures.append(outcome)
                elif isinstance(outcome, Exception):
                    failures.append(('session', 'session', 'internal'))
            for failure in failures:
                _report(*failure)
            if failures:
                await client.close(code=1008,reason='native method scope rejected')
    except Exception as error:
        failure = ('policy' if stage == 'upstream_admission' and isinstance(error, Denied)
                   else _transport_class(error) if stage == 'upstream_connect'
                   else 'transport' if stage == 'upstream_admission' and isinstance(error, OSError)
                   else 'internal')
        _report('session', stage, failure)
        await client.close(code=1008,reason='native method scope rejected')

async def _serve_session(client, handler, upstream, workdir, *, deadline=900):
    wait = ['upstream_not_ready']
    token = _DEADLINE_WAIT.set(wait)
    timer = asyncio.timeout(deadline)
    timer_token = _IDLE_TIMER.set((timer, deadline))
    try:
        async with timer:
            await handler(client,upstream,workdir)
    except TimeoutError:
        # Preserve existing close behavior, but only describe the session state
        # for expiration of this timer, not an unrelated inner TimeoutError.
        _report('session', 'session', 'deadline', waiting_for=wait[0] if timer.expired() else None)
        await client.close(code=1008,reason='native gate deadline')
    except asyncio.CancelledError:
        _report('session', 'session', 'cancelled')
        raise
    finally:
        _IDLE_TIMER.reset(timer_token)
        _DEADLINE_WAIT.reset(token)

async def run(frontend, upstream, workdir, activated=False, *, listener=None, ready=None):
    active=0
    async def serve(ws):
        nonlocal active
        if active>=16:
            await ws.close(code=1013,reason='native gate capacity')
            return
        active+=1
        try:
            await _serve_session(ws,handler,upstream,workdir)
        finally:
            active-=1
    require(bool(Path(workdir).is_absolute()) and str(Path(workdir))==workdir)
    restricted_upstream(upstream)
    options=dict(origins=[None],compression=None,max_size=MAX_FRAME,max_queue=4,close_timeout=1)
    import logging
    logger=logging.getLogger('craft-codex-gate-quiet')
    logger.disabled=True
    options['logger']=logger
    require(not activated)
    if listener is not None:
        require(listener.family == socket.AF_UNIX and listener.type == socket.SOCK_STREAM and
                listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 1 and
                listener.getsockname() == frontend)
        options['sock'] = listener
        frontend = None
    else:
        path=Path(frontend)
        require(path.is_absolute() and path.parent.resolve(strict=True)==path.parent and
                path.parent.stat().st_uid==os.geteuid() and stat.S_IMODE(path.parent.stat().st_mode)==0o700)
        os.umask(0o177)
    async with unix_serve(serve,frontend,**options) as server:
        if ready is not None:
            ready()
        await server.serve_forever()
