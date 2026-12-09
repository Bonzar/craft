import asyncio
from contextlib import redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve
from websockets.exceptions import ConnectionClosedError

import gateway as g

WORK='/fixture/base-test'
THREAD='test-thread'
TURN='test-turn'
TEXT='SYNTHETIC'
def req(ident,m,p):
    return g.message(m,p,id=ident)
def thread():
    return {'cwd':WORK,'ephemeral':True,'sandbox':'read-only','approvalPolicy':'never',
        'environments':[],'runtimeWorkspaceRoots':[],'model':g.MODEL,'modelProvider':'openai',
        'allowProviderModelFallback':False,'baseInstructions':'synthetic','config':g.CONFIG,'dynamicTools':g.TOOLS}
def opened():
    return {'thread':{'id':THREAD,'ephemeral':True,'path':'must-not-forward'},
        'cwd':WORK,'sandbox':{'type':'readOnly','networkAccess':False},'approvalPolicy':'never',
        'model':g.MODEL,'modelProvider':'openai','reasoningEffort':'low','instructionSources':[]}
def turn():
    return {'threadId':THREAD,'input':[{'type':'text','text':TEXT,'text_elements':[]}],
            'outputSchema':{'type':'object'}}
def callback(**changes):
    return req('callback:1','item/tool/call', {
        'threadId':THREAD,'turnId':TURN,'callId':'call:1','namespace':None,
        'tool':'frozen_capture','arguments':{'action':'search','query':TEXT},**changes})
def answer():
    return g.result('callback:1',{'success':True,'contentItems':[{'type':'inputText','text':TEXT}]})
def complete():
    return g.message('turn/completed',{'threadId':THREAD,'turn':{'id':TURN,'status':'completed',
        'items':[{'type':'agentMessage','phase':'final_answer','id':'item:1','text':'{}'}]}})
def ready():
    gate=g.Gate(WORK)
    gate.client(g.encode(req(1,'initialize',g.INIT)))
    gate.server(g.encode(g.result(1,{'userAgent':'codex/'+g.VERSION})))
    gate.client(g.encode(g.message('initialized',{})))
    gate.client(g.encode(req(2,'thread/start',thread())))
    gate.server(g.encode(g.result(2,opened())))
    gate.client(g.encode(req(3,'mcpServerStatus/list',
        {'threadId':THREAD,'limit':1,'detail':'toolsAndAuthOnly'})))
    gate.server(g.encode(g.result(3,{'data':[],'nextCursor':None})))
    return gate
def active():
    gate=ready()
    gate.client(g.encode(req(4,'turn/start',turn())))
    gate.server(g.encode(g.result(4,{'turn':{'id':TURN}})))
    return gate

class Boundary(unittest.TestCase):
    def test_client_method_and_parameter_denials(self):
        for method in ('getAuthStatus','account/logout','config/value/write','fs/readFile',
                       'command/exec','environment/add','thread/resume','turn/steer','shell/exec'):
            with self.subTest(method=method), self.assertRaises(g.Denied):
                ready().client(g.encode(req(4,method,{})))
        for field,value in (('environments',[{'id':'other'}]),('cwd','/other'),
                            ('sandbox','danger-full-access'),('permissions','default'),
                            ('config',{**g.CONFIG,'features.shell_tool':True})):
            gate=g.Gate(WORK)
            gate.phase='initialized'
            with self.assertRaises(g.Denied):
                gate.client(g.encode(req(1,'thread/start',{**thread(),field:value})))
        with self.assertRaises(g.Denied):
            ready().client(g.encode(req(4,'turn/start',{**turn(),'threadId':'other'})))
        with self.assertRaises(g.Denied):
            g.decode('{"id":1,"id":2}')

    def test_tool_correlation(self):
        for changes in ({'threadId':'other'},{'turnId':'other'},{'tool':'read_file'},
                        {'namespace':'shell'},{'arguments':{'action':'search','path':'/other'}}):
            with self.subTest(changes=changes),self.assertRaises(g.Denied):
                active().server(g.encode(callback(**changes)))
        gate=active()
        with self.assertRaises(g.Denied):
            gate.client(g.encode(answer()))
        self.assertEqual(g.decode(gate.server(g.encode(callback()))),callback())
        with self.assertRaises(g.Denied):
            gate.server(g.encode(callback()))
        self.assertEqual(g.decode(gate.client(g.encode(answer()))),answer())
        with self.assertRaises(g.Denied):
            gate.client(g.encode(answer()))
        self.assertEqual(g.decode(gate.server(g.encode(complete())))['params']['turn']['id'],TURN)
        self.assertIsNone(gate.turn)

    def test_egress_policy(self):
        gate=active()
        self.assertIsNone(gate.server(g.encode(g.message('account/updated',{'token':'no'}))))
        with self.assertRaises(g.Denied):
            gate.server(g.encode(req(33,'item/commandExecution/requestApproval',{})))
        with self.assertRaises(g.Denied):
            gate.server(g.encode(g.result(999,{'secret':'no'})))
        self.assertIsNone(gate.server(g.encode(g.message('item/completed',{
            'threadId':THREAD,'turnId':TURN,'item':{'type':'commandExecution','hidden':'do not relay'}}))))
        pending=active()
        pending.server(g.encode(callback()))
        with self.assertRaises(g.Denied):
            pending.server(g.encode(complete()))

class Transport(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        g._reported_at.clear()

    def test_diagnostic_rate_per_category_is_bounded(self):
        out = StringIO()
        with redirect_stderr(out), patch.object(g.time, 'monotonic', return_value=30):
            for _ in range(20):
                g._report('native_to_base', 'receive', 'disconnect')
            g._report('native_to_base', 'decode_or_policy', 'encoding')
            g._report('private_identifier', 'receive', 'disconnect')
        with redirect_stderr(out), patch.object(g.time, 'monotonic', return_value=91):
            g._report('native_to_base', 'receive', 'disconnect')
        reports=[json.loads(row)['failure'] for row in out.getvalue().splitlines()]
        self.assertEqual(reports, ['disconnect','disconnect','encoding','disconnect'])

    async def test_native_unix_roundtrip_and_denied_request(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as temp:
            path=Path(temp).resolve()
            upstream=path/'up'
            frontend=path/'front'
            seen=[]
            async def fixture(conn):
                async for raw in conn:
                    f=g.decode(raw)
                    seen.append(f.get('method','tool-result'))
                    if 'method' not in f:
                        if f==answer():
                            await conn.send(g.encode(complete()))
                        continue
                    ident=f.get('id'); m=f['method']
                    if m=='initialize':
                        val={'userAgent':'test/'+g.VERSION,'secret':'never forward'}
                    elif m=='initialized':
                        continue
                    elif m=='thread/start':
                        val=opened()
                    elif m=='mcpServerStatus/list':
                        val={'data':[],'nextCursor':None}
                    elif m=='turn/start':
                        val={'turn':{'id':TURN}}
                    else:
                        raise AssertionError('unauthorized forward')
                    await conn.send(g.encode(g.result(ident,val)))
                    if m=='turn/start':
                        await conn.send(g.encode(callback()))
            try:
                provider=await unix_serve(fixture,str(upstream))
            except PermissionError:
                self.skipTest('local sandbox denies AF_UNIX bind')
            async with provider:
                upstream.chmod(0o600)
                async with unix_serve(lambda ws:g.handler(ws,str(upstream),WORK),str(frontend)):
                    async with unix_connect(str(frontend),uri='ws://localhost') as base:
                        async def call(ident,m,p):
                            await base.send(g.encode(req(ident,m,p)))
                            return g.decode(await asyncio.wait_for(base.recv(),5))
                        self.assertEqual((await call(1,'initialize',g.INIT))['result'],
                                         {'userAgent':'codex/'+g.VERSION})
                        await base.send(g.encode(g.message('initialized',{})))
                        started=await call(2,'thread/start',thread())
                        self.assertNotIn('path',started['result']['thread'])
                        await call(3,'mcpServerStatus/list',{'threadId':THREAD,'limit':1,'detail':'toolsAndAuthOnly'})
                        await call(4,'turn/start',turn())
                        self.assertEqual(g.decode(await asyncio.wait_for(base.recv(),5)),callback())
                        await base.send(g.encode(answer()))
                        self.assertEqual(g.decode(await asyncio.wait_for(base.recv(),5)),complete() | {
                            'params':{'threadId':THREAD,'turn':complete()['params']['turn'] | {'error':None}}})
                        await base.send(g.encode(req(5,'getAuthStatus',{'includeToken':True})))
                        with self.assertRaises(ConnectionClosedError):
                            await asyncio.wait_for(base.recv(),5)
            self.assertEqual(seen,['initialize','initialized','thread/start','mcpServerStatus/list','turn/start','tool-result'])

    async def test_sanitized_close_taxonomy_on_unix_gateway(self):
        marker = 'PRIVATE-fixture-token/thread/path'
        cases = [
            ('policy', 'base_to_native', 'decode_or_policy'),
            ('encoding', 'native_to_base', 'decode_or_policy'),
            ('disconnect', 'native_to_base', 'receive'),
            ('upstream_rejected', 'native_to_base', 'decode_or_policy'),
            ('unexpected_eof', 'native_to_base', 'receive'),
        ]
        for failure, direction, stage in cases:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory(dir='/tmp') as temp:
                path = Path(temp).resolve()
                upstream, frontend = path/'up', path/'front'
                received = []
                async def fixture(conn):
                    async for raw in conn:
                        received.append(raw)
                        if failure == 'encoding':
                            await conn.send('{"private":"' + marker)
                        elif failure == 'disconnect':
                            await conn.close(code=1011, reason=marker)
                            return
                        elif failure == 'upstream_rejected':
                            await conn.send(g.encode({'jsonrpc':'2.0','id':1,
                                'error':{'code':-32000,'message':marker}}))
                            return
                        elif failure == 'unexpected_eof':
                            await conn.close()
                            return

                try:
                    provider = await unix_serve(fixture, str(upstream))
                except PermissionError:
                    self.skipTest('local sandbox denies AF_UNIX bind')
                output = StringIO()
                async with provider:
                    upstream.chmod(0o600)
                    with redirect_stderr(output):
                        async with unix_serve(lambda ws:g.handler(ws,str(upstream),WORK), str(frontend)):
                            async with unix_connect(str(frontend), uri='ws://localhost') as base:
                                if failure == 'policy':
                                    await base.send(g.encode(req(5, 'getAuthStatus', {'value':marker})))
                                else:
                                    await base.send(g.encode(req(1, 'initialize', g.INIT)))
                                if failure == 'unexpected_eof':
                                    await asyncio.wait_for(base.wait_closed(), 5)
                                    self.assertEqual(base.close_code, 1000)
                                else:
                                    with self.assertRaises(ConnectionClosedError) as caught:
                                        await asyncio.wait_for(base.recv(), 5)
                                    self.assertEqual(caught.exception.rcvd.code, 1008)
                                    self.assertEqual(caught.exception.rcvd.reason, 'native method scope rejected')
                self.assertEqual(json.loads(output.getvalue()), {
                    'event':'native_gate_failure','direction':direction,'stage':stage,'failure':failure})
                self.assertNotIn(marker, output.getvalue())
                if failure == 'policy':
                    self.assertEqual(received, [])
                else:
                    self.assertEqual(received, [g.encode(req(1,'initialize',g.INIT))])

    async def test_unix_handshake_failure_and_clean_peer_close(self):
        for failure in ('protocol', None):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory(dir='/tmp') as temp:
                path = Path(temp).resolve()
                upstream, frontend = path/'up', path/'front'
                async def non_websocket(reader, writer):
                    try:
                        await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
                        writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n')
                        await writer.drain()
                    finally:
                        writer.close()
                        await writer.wait_closed()
                async def ordinary_close(conn):
                    await conn.close()
                try:
                    provider = (await asyncio.start_unix_server(non_websocket, str(upstream)) if failure
                                else await unix_serve(ordinary_close, str(upstream)))
                except PermissionError:
                    self.skipTest('local sandbox denies AF_UNIX bind')
                output = StringIO()
                async with provider:
                    upstream.chmod(0o600)
                    with redirect_stderr(output):
                        async with unix_serve(lambda ws:g.handler(ws,str(upstream),WORK), str(frontend)):
                            async with unix_connect(str(frontend), uri='ws://localhost') as base:
                                await asyncio.wait_for(base.wait_closed(), 5)
                                self.assertEqual(base.close_code, 1008 if failure else 1000)
                if failure:
                    self.assertEqual(json.loads(output.getvalue()), {
                        'event':'native_gate_failure','direction':'session',
                        'stage':'upstream_connect','failure':'protocol'})
                else:
                    self.assertEqual(output.getvalue(), '')

    async def test_deadline_and_external_cancellation_remain_distinct(self):
        class Client:
            def __init__(self):
                self.closes=[]
            async def close(self, *, code, reason):
                self.closes.append((code,reason))
        async def blocked(client, upstream, workdir):
            begun.set()
            await asyncio.Future()

        for case in ('deadline','cancelled'):
            with self.subTest(case=case):
                output, client, begun = StringIO(), Client(), asyncio.Event()
                with redirect_stderr(output):
                    if case == 'deadline':
                        await g._serve_session(client, blocked, 'private-socket', WORK, deadline=.01)
                        self.assertEqual(client.closes, [(1008,'native gate deadline')])
                    else:
                        task=asyncio.create_task(g._serve_session(client, blocked, 'private-socket', WORK))
                        await begun.wait()
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                        self.assertEqual(client.closes, [])
                self.assertEqual(json.loads(output.getvalue()), {
                    'event':'native_gate_failure','direction':'session','stage':'session','failure':case})
                self.assertNotIn('private-socket', output.getvalue())

if __name__=='__main__':
    unittest.main()
