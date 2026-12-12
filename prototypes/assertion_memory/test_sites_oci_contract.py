"""Fictional same-DB OCI hosted operations through the exact ASGI listener."""
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from starlette.responses import JSONResponse

from .browser_surface import browser_surface
from .http_server import create_http_app
from .mcp_server import ServiceConfig
from .release_catalog import export
from .sites_browser_lane import attach_hosted_sites

MODULES = ('private_host', 'vm_relay', 'policy', 'compile_functional_release')


async def exercise(lane='prod',enrolled=False,sites=True):
    saved_modules = {name:sys.modules.get(name) for name in MODULES}
    with TemporaryDirectory() as tmp:
        root=Path(tmp).resolve()
        source=Path(__file__).resolve().parents[2]
        sub=Path('tools/assertion-memory-hosted-mcp')
        (root/sub).mkdir(parents=True)
        for name in MODULES:
            shutil.copyfile(source/sub/(name+'.py'),root/sub/(name+'.py'))
        sys.path.insert(0,str(root/sub))
        for name in MODULES:
            sys.modules.pop(name,None)
        try:
            import private_host
            archive, revision, tag = 'a'*64, 'b'*40, 'assertion-memory-v9.0.0'
            packaged = {'BASE_RELEASE_TAG':tag.encode(),'REVISION':revision.encode(),
                        'mcp-tool-schema.json':json.dumps(await export(revision)).encode()}
            for name in ('mcp_server','operation_registry'):
                relative='prototypes/assertion_memory/'+name+'.py'
                packaged[relative]=(source/relative).read_bytes()
            for name, raw in packaged.items():
                path=root/name
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(raw)
            (root/'SHA256SUMS').write_text(''.join(sha256(raw).hexdigest()+'  ./'+name+'\n'
                                                   for name,raw in packaged.items()))
            database=root/'fictional.sqlite3'
            legacy, read, effect = 'c'*64, 'd'*64, 'e'*64
            assert not (root/'machine-devices').exists()
            mount=private_host.factory(lane, root, None, legacy, portable_database=database,
                    expected_artifact=(tag,archive),oci_sites_tokens=(read,effect) if sites else None,oci=True)
            registry=mount.machine_device_registry
            assert registry.machine_digests()==() and registry.status()['items']==[]
            if enrolled:
                key=('f' if lane=='test' else 'b')*64
                other=('b' if lane=='test' else 'f')*64
                selected=sha256(key.encode()).hexdigest()
                async def change(action,fingerprint):
                    from contextlib import nullcontext
                    from starlette.applications import Starlette
                    from .browser_api.app import Boundary, make_routes
                    from .browser_api.auth import COOKIE, OwnerStore
                    from .browser_api.browser_owner_api import BrowserOwnerAPI
                    from .browser_api.common import APIError
                    from .browser_api.device_owner_http import PATH
                    owner=OwnerStore(root/'browser-owner','synthetic owner credential')
                    cookie,csrf=owner.login('synthetic owner credential','same-peer')
                    browser=BrowserOwnerAPI(stage=lane,perform=lambda *x:None,
                                            queue_snapshot=lambda **kw:{'stage':lane,'capabilities':{}})
                    browser.attach_machine_devices(registry,nullcontext,mount.release_identity)
                    async def api_error(request,error):
                        return JSONResponse({'code':error.code},status_code=error.status)
                    ui=Starlette(routes=make_routes(browser),exception_handlers={APIError:api_error})
                    ui.add_middleware(Boundary)
                    ui.state.browser_owner_api=browser
                    ui.state.owner=owner
                    ui.state.public_origin='https://example.test'
                    async with AsyncClient(transport=ASGITransport(app=ui),base_url=ui.state.public_origin) as web:
                        assert (await web.get(PATH)).status_code==401
                        web.cookies.set(COOKIE,cookie)
                        status=await web.get(PATH)
                        assert status.status_code==200
                        assert status.json()['stage']==lane
                        if action=='enroll':
                            assert status.json()['items']==[]
                        body=dict(stage=lane,action=action,fingerprint=fingerprint,
                                  expected_revision=status.json()['revision'])
                        if action=='enroll': body['label']='Offline fixture'
                        headers={'origin':ui.state.public_origin,'x-csrf-token':csrf}
                        assert (await web.post(PATH+'/prepare',json=body,headers=headers|{'x-csrf-token':'bad'})).status_code==403
                        prepared=await web.post(PATH+'/prepare',json=body,headers=headers)
                        assert prepared.status_code==200
                        headers['x-csrf-token']=prepared.json()['operation_proof']
                        assert (await web.put(PATH,json=body,headers=headers)).status_code==200
            private=create_http_app(ServiceConfig(db=str(database),provider='none',_deployment_stage=lane),legacy,'example.test',
                                    background=False,neutral_factory=mount)
            async def graph(scope,receive,send):
                await JSONResponse({'browser':True})(scope,receive,send)
            public=browser_surface(graph)
            if sites:
                public=attach_hosted_sites(public,private,lane)
            async with private.lifespan(), AsyncClient(transport=ASGITransport(app=public),
                                                          base_url='https://example.test') as client:
                async def call(path, header, key, operation='catalog', arguments=None, pins=None):
                    data={'request_id':str(uuid4()),'operation':operation,'arguments':arguments or {}}
                    if pins:
                        data['expected']=pins
                    return await client.post(path,json=data,headers={header:'Bearer '+key})
                rp,ep=f'/memory-mcp-{lane}-tools',f'/memory-mcp-{lane}-effects'
                rh,eh=f'X-Memory-MCP-{lane}-Read-Auth',f'X-Memory-MCP-{lane}-Effects-Auth'
                def pins(d):
                    return {k:d[k] for k in ('release','generation','catalog_sha256')}
                if sites:
                    for path, header, invalid in ((rp,rh,effect),(ep,eh,read)):
                        for rejected in (invalid,legacy):
                            assert (await call(path,header,rejected)).status_code==401
                        assert (await call(path,'Authorization',read)).status_code==401
                    assert (await call('/mcp','Authorization',legacy)).status_code==404
                    assert (await call(f'/memory-api-{lane}',eh,effect)).status_code==404
                    opposite='test' if lane=='prod' else 'prod'
                    assert (await call(f'/memory-mcp-{opposite}-tools',rh,read)).status_code==404
                    rc, ec = (await call(rp,rh,read)).json(), (await call(ep,eh,effect)).json()
                    assert rc['environment']==ec['environment']==lane
                    assert 'memory_capture_batch' in {m['name'] for m in ec['tools']}
                    assert 'memory_capture_batch' not in {m['name'] for m in rc['tools']}
                    assert (rc['release'],rc['generation'])==(ec['release'],ec['generation'])
                    assert rc['catalog_sha256']!=ec['catalog_sha256']
                    assert 'memory_capture_message' not in {m['name'] for m in rc['tools']}
                    saved=await call(ep,eh,effect,'memory_capture_message',{
                        'session_id':'synthetic-plugin-contract','message_id':'fake-001',
                        'actor_id':'fictional-user','role':'user','source':'fixture','text':'Fictional report only.',
                    },pins(ec))
                    assert saved.status_code==200, saved.text
                    got=await call(rp,rh,read,'memory_status',{'section':'overview'},pins(rc))
                    assert got.status_code==200 and got.json()['result']['event_count']==1,got.text
                else:
                    assert (await call(rp,rh,read)).status_code==404
                    assert (await call(ep,eh,effect)).status_code==404
                assert (await client.get('/api/v1/health')).status_code==200
                if enrolled:
                    assert hasattr(mount,'machine_device_registry')
                    assert (await call(f'/memory-api-{lane}','Authorization',key)).status_code==404
                    async with AsyncClient(transport=ASGITransport(app=private,client=('198.51.100.12',1)),
                                           base_url='https://example.test') as untrusted:
                        denied=await untrusted.post(f'/memory-api-{lane}',headers={'Authorization':'Bearer '+key},
                                                    json={'request_id':str(uuid4()),'operation':'catalog','arguments':{}})
                        assert denied.status_code==404
                    async with AsyncClient(transport=ASGITransport(app=private,client=('127.0.0.1',1)),
                                           base_url='https://example.test') as local:
                        async def machine(token,operation,arguments,expected=None):
                            p={'request_id':str(uuid4()),'operation':operation,'arguments':arguments}
                            if expected is not None: p['expected']=expected
                            return await local.post(f'/memory-api-{lane}',headers={'Authorization':'Bearer '+token},json=p)
                        for wrong in (key,other,effect,read,legacy):
                            assert (await machine(wrong,'catalog',{})).status_code==401
                        await change('enroll',selected)
                        info=(await machine(key,'catalog',{})).json()
                        assert (info['environment'],info['capability'])==(lane,'machine')
                        assert 'memory_capture_batch' in {m['name'] for m in info['tools']}
                        identity=pins(info)
                        session='synthetic-oci-native-batch'
                        reg=await machine(key,'memory_ingest_register',{
                            'session_id':session,'producer_id':'fixture'},identity)
                        assert reg.status_code==200,reg.text
                        stream=reg.json()['result']
                        msg=dict(session_id=session,message_id='one',actor_id='fixture',role='user',
                                 source='urn:fixture',text='Local route fixture.',
                                 delivery={k:stream[k] for k in ('stream_id','epoch')}|{'seq':1})
                        second=msg|dict(message_id='two',actor_id='assistant-fixture',role='assistant',
                                        text='A related response in ordinary autocapture.',
                                        delivery=msg['delivery']|{'seq':2})
                        args=dict(batch_id='a'*64,messages=[msg,second])
                        ack=await machine(key,'memory_capture_batch',args,identity)
                        assert ack.status_code==200,ack.text
                        event_ids=[r['event']['id'] for r in ack.json()['result']['receipts']]
                        assert len(set(event_ids))==2
                        replay=await machine(key,'memory_capture_batch',args,identity)
                        assert replay.status_code==200,replay.text
                        assert [r['event']['id'] for r in replay.json()['result']['receipts']]==event_ids
                        from contextlib import closing
                        import sqlite3
                        with closing(sqlite3.connect(database)) as db:
                            assert db.execute('SELECT state FROM memory_capture_batches').fetchall()==[('pending',)]
                            seen=set(db.execute('SELECT event_id,status,phase FROM memory_capture_jobs '
                                'WHERE event_id IN (?,?)',event_ids))
                            assert seen=={(event,'waiting_model','extract') for event in event_ids},seen
                            assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
                        await change('revoke',selected)
                        assert (await machine(key,'catalog',{})).status_code==401
                        assert (await call(ep,eh,effect)).status_code==(200 if sites else 404)
        finally:
            sys.path.remove(str(root/sub))
            for name, original in saved_modules.items():
                sys.modules.pop(name,None)
                if original is not None:
                    sys.modules[name]=original


class OciSitesContractTest(TestCase):
    def test_exact_same_store_and_separate_keys(self):
        asyncio.run(exercise())

    def test_both_lanes_identical_private_and_revocable_without_altering_sites(self):
        for lane in ("test", "prod"):
            for sites in (False,True):
                with self.subTest(lane=lane,sites=sites):
                    asyncio.run(exercise(lane,True,sites))
