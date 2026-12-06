"""Only disposable SQLite fixtures: stale built and persisted projections cannot return."""
import asyncio
import json
import sqlite3
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from prototypes.assertion_memory.browser_api.common import APIError
from prototypes.assertion_memory.browser_api.manager import GraphManager
from prototypes.assertion_memory.browser_api.providers.assertion_memory import AssertionMemorySource
from prototypes.assertion_memory.browser_api.projection import prepare
from test_live import LiveFixture

class ResetSafety(LiveFixture,unittest.IsolatedAsyncioTestCase):
    def clear(self):
        from contextlib import nullcontext
        from prototypes.assertion_memory.queue_owner_domain import owner_operations
        reset=owner_operations(database=self.source_path.resolve(),stage='test',
                               release_lease=nullcontext,identity=lambda:('fixture','exact-build'))
        status=reset('clear_prepare',{})
        self.assertTrue(status['can_clear'])
        self.assertTrue(reset('clear_commit',{'expected_revision':status['revision']})['cleared'])

    async def test_sse_historical_reader_crosses_neither_reset_nor_restart(self):
        selection={'mode':'known_then','at':'2025-02-01T00:00:00.000000+00:00','history':True,'undated':'separate'}
        old=await self.graph(selection)
        async def still_open(): return False
        stream=self.manager.events(SimpleNamespace(query_params={'revision':old.revision},headers={},is_disconnected=still_open))
        self.assertIn('event: hello',await anext(stream))
        self.clear()
        reset=await asyncio.wait_for(anext(stream),2)
        self.assertIn('event: reset',reset)
        self.assertIn('database_cleared',reset)
        await stream.aclose()
        with self.assertRaises(APIError):
            self.manager.get(old.revision)
        fresh=await self.graph()
        self.assertEqual(fresh.manifest['counts']['nodes'],0)
        self.assertNotEqual(fresh.directory.parent,old.directory.parent)
        restarted=GraphManager(AssertionMemorySource(self.source_path),self.root/'cache')
        try:
            with self.assertRaises(APIError):
                restarted.get(old.revision)
            self.assertEqual(restarted.get(fresh.revision).manifest['counts']['nodes'],0)
        finally:
            await restarted.stop()

    async def test_purge_removes_private_file_caches_after_reset_without_touching_other_scopes(self):
        from hashlib import sha256
        from prototypes.assertion_memory.browser_api.database_generation import epoch_name
        old=await self.graph()
        provider=sha256(self.manager.source.provider_id.encode()).hexdigest()
        ir=self.root/'source-ir'/provider
        ir.parent.mkdir(mode=0o700)
        ir.mkdir(mode=0o700)
        retired=ir/('a'*64)
        retired.mkdir(mode=0o700)
        interrupted=ir/'.building-a1b2c3d4'
        interrupted.mkdir(mode=0o700)
        (interrupted/'source.sqlite3').write_bytes(b'incomplete-old-private-source')
        stale=retired/'source.sqlite3'
        stale.write_bytes(b'only-synthetic-old-source')
        stale.chmod(0o600)
        unrelated=self.root/'embedding-models'
        unrelated.mkdir()
        control=unrelated/'weights'
        control.write_bytes(b'never-delete')
        self.clear()
        fresh=await self.graph()
        generation=self.manager.read_generation()
        current=ir/'database-epochs'/epoch_name(generation)/('b'*64)
        for path in (current.parent.parent,current.parent,current):
            path.mkdir(mode=0o700)
        active=current/'source.sqlite3'
        active.write_bytes(b'only-synthetic-current-source')
        active.chmod(0o600)
        for _ in range(25):
            if not old.directory.exists() and not retired.exists():
                break
            self.manager.cleanup_reset(generation)
            await asyncio.sleep(.1)
        self.assertFalse(old.directory.exists())
        self.assertFalse(retired.exists())
        self.assertFalse(interrupted.exists())
        self.assertTrue(fresh.directory.exists())
        self.assertEqual(active.read_bytes(),b'only-synthetic-current-source')
        self.assertEqual(control.read_bytes(),b'never-delete')

    async def test_old_worker_can_finish_io_but_cannot_republish(self):
        arrived=threading.Event(); resume=threading.Event(); olds=[]
        def blocked(*args):
            graph=prepare(*args)
            if not olds:
                olds.append(graph)
                arrived.set()
                if not resume.wait(4): raise AssertionError('old worker would leak')
            return graph
        selection={'mode':'current','at':None,'history':False,'undated':'separate'}
        with patch('prototypes.assertion_memory.browser_api.manager.prepare',side_effect=blocked):
            try:
                self.assertIsNone(await self.manager.ensure(selection))
                self.assertTrue(await asyncio.to_thread(arrived.wait,3))
                self.clear()
                fresh=await self.graph(selection)
                self.assertEqual(fresh.manifest['counts']['nodes'],0)
            finally:
                resume.set()
            await asyncio.gather(*list(self.manager._epoch_tasks))
        self.assertNotIn(olds[0].revision,self.manager.graphs)
        self.assertIs(self.manager.get(fresh.revision),fresh)
        with self.assertRaises(APIError):
            self.manager.get(olds[0].revision)

class HttpReset(unittest.TestCase):
    def test_owner_old_manifest_binary_and_card_fail_closed_after_clear(self):
        from pathlib import Path
        import tempfile
        import time
        from starlette.testclient import TestClient
        from prototypes.assertion_memory.browser_api.app import create_app
        from test_service import fixture
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            self.source_path=root/'source.sqlite3'
            fixture(self.source_path)
            with TestClient(create_app(self.source_path,root/'state',password='owner-test-strong')) as client:
                self.assertEqual(client.post('/api/v1/session',json={'password':'owner-test-strong'},
                                            headers={'origin':'http://testserver'}).status_code,200)
                def manifest():
                    for _ in range(100):
                        response=client.get('/api/v1/graph')
                        self.assertIn(response.status_code,(200,202))
                        if response.status_code==200:
                            return response.json()
                        time.sleep(.02)
                    self.fail('No manifest')
                first=manifest()
                rev=first['revision']
                self.assertEqual(client.get('/api/v1/graph/'+rev+'/nodes.bin').status_code,200)
                ResetSafety.clear(self)
                for suffix in ('nodes.bin','nodes/0'):
                    self.assertEqual(client.get('/api/v1/graph/'+rev+'/'+suffix).status_code,409)
                self.assertIn('database_cleared',client.get('/api/v1/events',params={'revision':rev}).text)
                self.assertEqual(manifest()['counts']['nodes'],0)

    def test_readiness_key_only_authorizes_exact_get_in_each_lane(self):
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from starlette.testclient import TestClient
        from prototypes.assertion_memory.browser_api.app import create_app
        key={'test':'a'*64,'prod':'b'*64}
        scope_path='/api/v1/capabilities?database_clear_scope=1'
        for stage in key:
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                synthetic=root/'synthetic.sqlite3'
                import sqlite3
                with sqlite3.connect(synthetic): pass
                auth=root/'visual-reset-read.key';auth.write_text(key[stage]);auth.chmod(0o400)
                wrong=root/'legacy-graph-read.key';wrong.write_text('c'*64);wrong.chmod(0o400)
                with patch('prototypes.assertion_memory.browser_api.database_generation.clear_scope_binding',
                           return_value=lambda source: stage if source==synthetic else None):
                    app=create_app(synthetic,root/'state',password='owner-test-strong',
                                   database_clear_lane=stage,database_clear_read_token_file=auth,
                                   bridge_read_token_file=wrong)
                remote=TestClient(app,client=('203.0.113.10',50000))
                self.assertEqual(remote.get(scope_path,headers={'Authorization':'Bearer '+key[stage]}).status_code,401)
                remote.close()
                with TestClient(app,client=('127.0.0.1',50000)) as client:
                    bearer=lambda val: {'Authorization':'Bearer '+val}
                    good=bearer(key[stage]);opposite=bearer(key['prod' if stage=='test' else 'test'])
                    self.assertEqual(client.get(scope_path,headers=good).json()['stage'],stage)
                    self.assertEqual(client.get(scope_path,headers=opposite).status_code,401)
                    self.assertEqual(client.get(scope_path,headers=bearer('c'*64)).status_code,404)
                    for path in ('/api/v1/capabilities','/api/v1/capabilities?database_clear_scope=1&other=1',
                                 '/api/v1/capabilities?database_clear_scope=%31','/api/v1/graph','/api/v1/nodes/x',
                                 '/api/v1/search','/api/v1/bookmarks','/api/v1/events'):
                        self.assertEqual(client.get(path,headers=good).status_code,401,path)
                    self.assertEqual(client.head(scope_path,headers=good).status_code,401)
                    self.assertEqual(client.post(scope_path,headers=good).status_code,401)
                    self.assertFalse(client.get('/api/v1/session',headers=good).json().get('authenticated'))
                    app.state.database_clear_binding=lambda _source:None
                    self.assertEqual(client.get(scope_path,headers=good).status_code,503)

    def test_canonical_private_search_source_ir_and_old_projection_are_reclaimed(self):
        from pathlib import Path
        import tempfile
        import time
        from starlette.testclient import TestClient
        from prototypes.assertion_memory.storage import MemoryStore
        from prototypes.assertion_memory.service import MemoryService
        from prototypes.assertion_memory.thought_store import ThoughtStore
        from prototypes.assertion_memory.thought_runtime import initialize_empty
        from prototypes.assertion_memory.browser_api.app import create_app
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            self.source_path=root/'synthetic.sqlite3'
            with MemoryStore(self.source_path) as store:
                MemoryService(store)
                self.assertTrue(initialize_empty(store))
                ThoughtStore(store).publish('synthetic-reset-marker')
            state=root/'state'
            token=root/'graph-loopback-only.key'
            token.write_text('a'*64)
            token.chmod(0o600)
            async def watch(_emit):
                await asyncio.Event().wait()
            dashboard=SimpleNamespace(stage='test',db=self.source_path,watch=watch)
            from unittest.mock import patch
            with patch('prototypes.assertion_memory.browser_api.database_generation.clear_scope_binding',
                       return_value=lambda source: 'test' if source==self.source_path else None):
                app=create_app(self.source_path,state,password='owner-test-strong',
                               database_clear_lane='test',database_clear_read_token_file=token,
                               queue_dashboard=dashboard)
            with TestClient(app,client=('127.0.0.1',50000)) as client:
                self.assertEqual(client.post('/api/v1/session',json={'password':'owner-test-strong'},
                                            headers={'origin':'http://testserver'}).status_code,200)
                def manifest():
                    for _ in range(100):
                        response=client.get('/api/v1/graph')
                        if response.status_code==200:
                            return response.json()
                        time.sleep(.02)
                    self.fail('No manifest')
                old=manifest()
                self.assertGreater(old['counts']['nodes'],0)
                scope_path='/api/v1/capabilities?database_clear_scope=1'
                self.assertEqual(client.get(scope_path).status_code,404)
                trusted_graph_headers={'Authorization':'Bearer '+'a'*64}
                scope=client.get(scope_path,headers=trusted_graph_headers)
                self.assertEqual(scope.status_code,200)
                self.assertEqual(scope.json()['stage'],'test')
                self.assertRegex(scope.json()['database_clear_scope'],r'^[a-f0-9]{64}$')
                csrf=client.get('/api/v1/session').json()['csrf_token']
                headers={'origin':'http://testserver','x-csrf-token':csrf}
                bookmark={'provider_id':'assertion-memory','object_id':'synthetic-node','object_kind':'node',
                          'label':'synthetic-deleted-bookmark'}
                self.assertEqual(client.put('/api/v1/bookmarks/wipe',json=bookmark,headers=headers).status_code,200)
                self.assertEqual(client.put('/api/v1/bookmarks/keep',json=bookmark|{'provider_id':'unrelated','label':'keep-me'},headers=headers).status_code,200)
                previous=list((state/'source-ir').glob('*/*/source.sqlite3'))
                self.assertTrue(previous)
                old_graph=state/'cache'/old['revision']
                self.assertTrue(old_graph.exists())
                ResetSafety.clear(self)
                self.assertEqual(client.get('/api/v1/graph/'+old['revision']+'/nodes.bin').status_code,409)
                fresh=manifest()
                self.assertEqual(fresh['counts']['nodes'],0)
                self.assertNotEqual(client.get(scope_path,headers=trusted_graph_headers).json(),scope.json())
                self.assertEqual(client.get('/api/v1/session').json()['csrf_token'],csrf)
                shown=client.get('/api/v1/bookmarks').json()['items']
                self.assertEqual([(item['id'],item['label']) for item in shown],[('keep','keep-me')])
                search=client.get('/api/v1/search',params={'q':'synthetic-reset-marker','revision':fresh['revision']})
                self.assertEqual(search.status_code,200)
                self.assertNotIn('synthetic-reset-marker',json.dumps(search.json().get('items',[])))
                for _ in range(40):
                    if not any(x.exists() for x in [old_graph,*previous]):
                        break
                    time.sleep(.1)
                self.assertFalse(any(x.exists() for x in [old_graph,*previous]))
                self.assertTrue(list((state/'source-ir').glob('*/database-epochs/*/*/source.sqlite3')))


class GraphReleaseSmokeTransport(unittest.TestCase):
    def setUp(self):
        import importlib.util
        from pathlib import Path
        smoke_path=(Path(__file__).resolve().parents[5]
                    /'tools/assertion-memory-qa/vm/test-health.py')
        spec=importlib.util.spec_from_file_location('graph_release_smoke',smoke_path)
        self.smoke=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.smoke)

    def test_public_secure_cookie_and_loopback_release_smoke_both_preserved(self):
        import hashlib
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from prototypes.assertion_memory.browser_api.app import create_app
        from starlette.testclient import TestClient
        from test_service import fixture

        for public_origin in (None,'https://synthetic-test-graph.example',self.smoke.TEST_PUBLIC_ORIGIN):
            with self.subTest(public_origin=public_origin), TemporaryDirectory() as tmp:
                r=Path(tmp)
                db=r/'test.sqlite3'
                fixture(db)
                old=hashlib.sha256(db.read_bytes()).digest()
                password='synthetic-test-owner-strong'
                app=create_app(db,r/'state',password=password,public_origin=public_origin)
                if public_origin==self.smoke.TEST_PUBLIC_ORIGIN:
                    with TestClient(app,base_url=self.smoke.LOCAL_GRAPH,follow_redirects=False) as c:
                        self.smoke.graph(c,password,deadline_seconds=3)
                with TestClient(app,base_url=self.smoke.LOCAL_GRAPH,follow_redirects=False) as c:
                    login=c.post('/api/v1/session',json={'password':password})
                    self.assertEqual(login.status_code,200)
                    self.assertEqual(next(iter(login.cookies.jar)).secure,public_origin is not None)
                    if public_origin is not None:
                        self.assertEqual(c.get('/api/v1/graph').status_code,401)
                self.assertEqual(hashlib.sha256(db.read_bytes()).digest(),old)

    def test_location_is_fixed_and_login_or_graph_redirect_is_not_followed(self):
        import httpx
        for url in ('https://synthetic-external.example','http://localhost:8892',
                    'http://localhost:8891','http://127.0.0.1:8891/wrong'):
            fake=httpx.Client(base_url=url,trust_env=False,transport=httpx.MockTransport(
                lambda request: self.fail('No HTTP request is allowed to this base URL')))
            with fake,self.assertRaisesRegex(ValueError,'fixed loopback'):
                self.smoke.graph(fake,'synthetic-passphrase')
        for redirect_path in ('/api/v1/session','/api/v1/graph'):
            seen=[]
            def reply(req):
                # Assert only on path/method; no cookie or password in logs.
                self.assertEqual(req.url.host,'127.0.0.1')
                self.assertEqual(req.url.port,8891)
                path=req.url.path
                seen.append(path)
                if path==redirect_path and len(seen)>1:
                    return httpx.Response(307,headers={'Location':'https://synthetic-external.example/'})
                if path=='/api/v1/graph':
                    return httpx.Response(401)
                if path=='/api/v1/session':
                    self.assertEqual(req.headers['origin'],self.smoke.TEST_PUBLIC_ORIGIN)
                    return httpx.Response(200,headers={'Set-Cookie':
                        'gv_session='+('x'*54)+'; Path=/api/v1; Secure; HttpOnly'})
                return httpx.Response(200)
            with httpx.Client(base_url=self.smoke.LOCAL_GRAPH,trust_env=False,follow_redirects=True,
                              transport=httpx.MockTransport(reply)) as fake:
                with self.assertRaisesRegex(ValueError,'loopback login|manifest unavailable'):
                    self.smoke.graph(fake,'synthetic-passphrase')
            self.assertEqual(seen[:3],['/api/v1/graph','/api/v1/health','/api/v1/session'])
