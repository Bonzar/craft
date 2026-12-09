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


async def exercise():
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
            mount=private_host.factory('prod', root, None, legacy, portable_database=database,
                                      expected_artifact=(tag,archive),oci_sites_tokens=(read,effect))
            private=create_http_app(ServiceConfig(db=str(database),provider='none'),legacy,'example.test',
                                    background=False,neutral_factory=mount)
            async def graph(scope,receive,send):
                await JSONResponse({'browser':True})(scope,receive,send)
            public=attach_hosted_sites(browser_surface(graph),private,'prod')
            async with private.lifespan(), AsyncClient(transport=ASGITransport(app=public),
                                                          base_url='https://example.test') as client:
                async def call(path, header, key, operation='catalog', arguments=None, pins=None):
                    data={'request_id':str(uuid4()),'operation':operation,'arguments':arguments or {}}
                    if pins:
                        data['expected']=pins
                    return await client.post(path,json=data,headers={header:'Bearer '+key})
                rp, ep = '/memory-mcp-prod-tools','/memory-mcp-prod-effects'
                rh, eh = 'X-Memory-MCP-Prod-Read-Auth','X-Memory-MCP-Prod-Effects-Auth'
                for path, header, invalid in ((rp,rh,effect),(ep,eh,read)):
                    for rejected in (invalid,legacy):
                        assert (await call(path,header,rejected)).status_code==401
                    assert (await call(path,'Authorization',read)).status_code==401
                assert (await call('/mcp','Authorization',legacy)).status_code==404
                assert (await call('/memory-api-prod',eh,effect)).status_code==404
                assert (await call('/memory-mcp-test-tools',rh,read)).status_code==404
                rc, ec = (await call(rp,rh,read)).json(), (await call(ep,eh,effect)).json()
                assert rc['environment']==ec['environment']=='prod'
                assert (rc['release'],rc['generation'])==(ec['release'],ec['generation'])
                assert rc['catalog_sha256']!=ec['catalog_sha256']
                assert 'memory_capture_message' not in {m['name'] for m in rc['tools']}
                def pins(d):
                    return {k:d[k] for k in ('release','generation','catalog_sha256')}
                saved=await call(ep,eh,effect,'memory_capture_message',{
                    'session_id':'synthetic-plugin-contract','message_id':'fake-001',
                    'actor_id':'fictional-user','role':'user','source':'fixture','text':'Fictional report only.',
                },pins(ec))
                assert saved.status_code==200, saved.text
                got=await call(rp,rh,read,'memory_status',{'section':'overview'},pins(rc))
                assert got.status_code==200 and got.json()['result']['event_count']==1,got.text
                assert (await client.get('/api/v1/health')).status_code==200
        finally:
            sys.path.remove(str(root/sub))
            for name, original in saved_modules.items():
                sys.modules.pop(name,None)
                if original is not None:
                    sys.modules[name]=original


class OciSitesContractTest(TestCase):
    def test_exact_same_store_and_separate_keys(self):
        asyncio.run(exercise())
