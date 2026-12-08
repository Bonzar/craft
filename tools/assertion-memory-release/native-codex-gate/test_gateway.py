import asyncio
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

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

if __name__=='__main__':
    unittest.main()
