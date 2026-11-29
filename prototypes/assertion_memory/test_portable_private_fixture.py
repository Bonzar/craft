"""Fictional portable authority smoke; OS root-owned selector custody remains host-owned."""
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from .http_server import create_http_app
from .mcp_server import ServiceConfig
from .release_catalog import export


async def exercise(root, lane):
    state = root/'state'
    state.mkdir(parents=True, mode=0o700)
    archive, revision = 'a'*64, 'b'*40
    tag = 'assertion-memory-v9.0.0'
    def install_pair(visual_sha):
        value=dict(base_revision=revision,base_sha=archive,visual_revision='1'*40,
                   visual_sha=visual_sha,runtime_sha='2'*64,requirements_sha='3'*64)
        seal=json.dumps(value,sort_keys=True,separators=(',',':')).encode()+b'\n'
        pair=root/'releases'/(revision+'-'+sha256(seal).hexdigest())
        (pair/'base').mkdir(parents=True)
        (pair/'.portable-pair-v1.json').write_bytes(seal)
        return pair
    old_pair=install_pair('4'*64)
    new_pair=install_pair('5'*64)
    artifact=new_pair/'base'

    def activate(pair):
        staging=root/'next'
        staging.symlink_to(pair)
        staging.replace(root/'current')

    activate(old_pair)
    (root/'deploy.lock').touch(mode=0o600)
    source = Path(__file__).resolve().parents[2]
    hosted = 'tools/assertion-memory-hosted-mcp'
    (artifact/hosted).mkdir(parents=True)
    for name in ('private_host','vm_relay','policy','compile_functional_release'):
        shutil.copyfile(source/hosted/(name+'.py'),artifact/hosted/(name+'.py'))
    sys.path.insert(0,str(artifact/hosted))
    for name in ('private_host','vm_relay','policy','compile_functional_release'):
        sys.modules.pop(name,None)
    import private_host
    assert private_host.paired_active(root)==(old_pair/'base',revision,archive)
    activate(new_pair)
    packaged = {'BASE_RELEASE_TAG':tag.encode(),'REVISION':revision.encode(),
                'mcp-tool-schema.json':json.dumps(await export(revision)).encode()}
    for name in ('mcp_server','operation_registry'):
        relative='prototypes/assertion_memory/'+name+'.py'
        packaged[relative]=(source/relative).read_bytes()
    for name, raw in packaged.items():
        path=artifact/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(raw)
    (artifact/'SHA256SUMS').write_text(''.join(sha256(raw).hexdigest()+'  ./'+name+'\n'
                                               for name,raw in packaged.items()))
    authority=root/'authority'
    authority.mkdir(mode=0o700)
    read,effects,machine='d'*64,'e'*64,'f'*64
    read_file=state/'private-operations-read-token'
    effect_file=state/'private-operations-effects-token'
    for path, value in ((read_file,read),(effect_file,effects)):
        path.write_text(value)
        path.chmod(0o600)
    selector=authority/'private-operations.json'
    selector.write_text(json.dumps(dict(capabilities=['baseline_read','intake_process'],
        read_token_file=str(read_file),effect_token_file=str(effect_file),
        machine_clients={'fictional-supplier':sha256(machine.encode()).hexdigest()})))
    read_regular=private_host.read_regular
    def synthetic_root_file(path, limit, **policy):
        # The fixture cannot create UID 0 files. Only the synthetic selector
        # is exempted; manifest, credentials and deploy lock use real checks.
        if path==selector and policy.get('owner')==0:
            policy['owner']=selector.stat().st_uid
        return read_regular(path,limit,**policy)
    database=state/'fictional.sqlite3'
    with patch.object(private_host,'read_regular',synthetic_root_file):
        mount=private_host.factory(lane,root,authority,'0'*64,
            portable_database=database,expected_artifact=(tag,archive),paired=True)
    app=create_http_app(ServiceConfig(db=str(database),provider='none'),'0'*64,'example.test',
                        background=False,neutral_factory=mount)
    async with app.lifespan(), AsyncClient(transport=ASGITransport(app=app),base_url='https://example.test') as client:
        async def call(key,route,operation,args=None,pins=None):
            payload={'request_id':str(uuid4()),'operation':operation,'arguments':args or {}}
            if pins is not None:
                payload['expected']=pins
            return await client.post(route,json=payload,headers={'Authorization':'Bearer '+key})
        machine_route='/memory-api-'+lane
        read_route='/memory-mcp-'+lane+'-tools'
        assert (await call(read,machine_route,'catalog')).status_code==401
        assert (await call(machine,read_route,'catalog')).status_code==401
        descriptor=(await call(machine,machine_route,'catalog')).json()
        expected={k:descriptor[k] for k in ('release','generation','catalog_sha256')}
        session='fictional-owner-batch'
        r=await call(machine,machine_route,'memory_ingest_register',
            dict(producer_id='fixture',session_id=session),expected)
        assert r.status_code==200, r.text
        stream=r.json()['result']
        messages=[{'session_id':session,'message_id':str(i),'actor_id':'synthetic','role':role,
            'text':'Fictional source evidence '+str(i),'source':'fixture',
            'delivery':{k:stream[k] for k in ('stream_id','epoch')}|{'seq':i}}
            for i,role in enumerate(('user','assistant'),1)]
        r=await call(machine,machine_route,'memory_capture_batch',
            dict(batch_id='c'*64,messages=messages),expected)
        assert r.status_code==200, r.text
        assert r.json()['result']['receipts'][1]['delivery']['acked_through']==2
        descriptor=(await call(read,read_route,'catalog')).json()
        expected={k:descriptor[k] for k in ('release','generation','catalog_sha256')}
        r=await call(read,read_route,'memory_status',{'section':'overview'},expected)
        assert r.status_code==200, r.text
        assert r.json()['result']['event_count']==2, r.text
        activate(old_pair)
        stale=await call(read,read_route,'memory_status',{'section':'overview'},expected)
        assert stale.status_code!=200, stale.text
    sys.path.remove(str(artifact/hosted))


if __name__=='__main__':
    with TemporaryDirectory() as tmp:
        for lane in ('test','prod'):
            asyncio.run(exercise(Path(tmp)/lane,lane))
            print(lane,'portable private machine capture + Sites exact read passed')
