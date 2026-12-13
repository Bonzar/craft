"""Exact release isolated native attributed variable-envelope persistence; no worker."""
import asyncio,importlib,json,os,sys
from hashlib import sha256
from uuid import uuid4
from datetime import datetime,timedelta,timezone
from pathlib import Path
import httpx
from .browser_listener import browser_listener
from .portable_runtime import Settings
from .pg_launch_readiness import mounted_connections
from .pg_sealed_profile import PACKAGE
from .capture_batch import validated_batch_material
from .pg_stock_intake_review import make_bound_review,_sql,_pack

SIZES=(1,2,3,7,128)
SESSION='pg72-fixed-session'
SCOPE='pg72-fixed-owner'
STREAM='pg72-fixed-stream'
EPOCH='pg72-fixed-epoch'
SEED=b'synthetic-only-72'
ACTORS={'assistant':'assistant:fixture','user':'source fixture','tool':'tool:fixture'}
ROLES=('user','assistant','user','tool','assistant')
def batch(n):
    return sha256(f'pg72-case-{n}'.encode()).hexdigest()

async def proof():
    if sys.argv[1:]!=['--disconnected-variable-intake-review']:
        raise SystemExit('explicit private envelope proof required')
    pre=Settings.load(os.environ,storage_preflight=True)
    assert (pre['stage'],pre['migration_version'],pre['normal_product_admission'])==('test',72,False)
    pg=mounted_connections('test')
    cfg=json.loads(Path(os.environ['ASSERTION_RUNTIME_CONFIG']).read_text())
    schema=cfg['storage']['postgres']['schema']
    relpath=PACKAGE/'tools/assertion-memory-hosted-mcp'
    sys.path.insert(0,str(relpath))
    relay=importlib.import_module('vm_relay')
    assert Path(relay.__file__).resolve()==relpath/'vm_relay.py'
    ident=(os.environ['ASSERTION_RUNTIME_RELEASE'],os.environ['ASSERTION_RUNTIME_GENERATION'])
    bearer=sha256(SEED).hexdigest()
    app=make_bound_review(relay,stage='test',schema=schema,issuer=pg['capture_issuer'],
                  exact_scope=(SESSION,SCOPE),identity=ident,
                  machine_resolver=lambda:(sha256(bearer.encode()).hexdigest(),),variable_held=True)
    def utter(n):
        role={2:'user',3:'assistant'}.get(n,ROLES[(n-1)%len(ROLES)])
        source='capture://pg72/'+role
        stamp=(datetime(2035,4,2,tzinfo=timezone.utc)+timedelta(seconds=n)).isoformat()
        return dict(session_id=SESSION,scope=SCOPE,message_id='pg72-'+str(n),
           actor_id=ACTORS[role],role=role,text='Synthetic scoped turn '+str(n),source=source,
           position=n*2,source_message_at=stamp,timezone='UTC',delivery=dict(stream_id=STREAM,epoch=EPOCH,seq=n))
    pos=1
    ids=[]
    async with browser_listener(app,cfg['private_port']):
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{cfg['private_port']}",trust_env=False,timeout=16) as c:
            async def ask(op,args,expected=None,path='/memory-api-test'):
                envelope=dict(request_id=str(uuid4()),operation=op,arguments=args)
                if expected is not None:envelope['expected']=expected
                return await c.post(path,json=envelope,headers={'Authorization':'Bearer '+bearer})
            cat=(await ask('catalog',{})).json()
            expected={k:cat[k] for k in ('release','generation','catalog_sha256')}
            async def send(n,rows,chosen=expected):
                return await ask('memory_capture_batch',dict(batch_id=batch(n),messages=rows),chosen)
            assert (await send(0,[])).status_code!=200
            assert (await send(129,[utter(j) for j in range(1,130)])).status_code!=200
            valid=[utter(1),utter(2),utter(3)]
            def change_last(**fields):return valid[:-1]+[valid[-1]|fields]
            for altered in (change_last(actor_id='forged'),change_last(source='capture://forged'),
                            change_last(role='unknown'),change_last(position=1),change_last(scope='neighbour'),
                            [valid[1],valid[0],valid[2]]):
                assert (await send(0,altered)).status_code!=200
            assert (await send(0,valid,expected|{'generation':'0'*64})).status_code==409
            # Even the scoped machine write role cannot bind the authorized stream to an unrelated
            # same-shaped scope if a trusted wrapper accidentally routes it past its own check.
            wrong_scope=[row|{'scope':'neighbour'} for row in valid]
            _,_,_,_,seq,members,request=validated_batch_material(batch(0),wrong_scope)
            packed=[_pack(row,batch(0)) for row in wrong_scope]
            fp=sha256(bearer.encode()).hexdigest()
            selector=sha256(('base-machine-grant-v1:test:'+fp).encode()).hexdigest()
            assert _sql(pg['capture_issuer'],f'SELECT {schema}.admit_current_attributed_variable_held(%s,%s,%s,%s,%s::bigint,%s,%s,%s::jsonb)',
                  (selector,batch(0),STREAM,EPOCH,seq,members,request,json.dumps(packed)))==(None,)

            for size in SIZES:
                end=pos+size
                rows=[utter(i) for i in range(pos,end)]
                got=await send(size,rows)
                assert got.status_code==200, (size,got.status_code,got.text[:420])
                receipts=got.json()['result']['receipts']
                assert [v['delivery']['acked_through'] for v in receipts]==list(range(pos,end))
                repeat=await send(size,rows)
                assert repeat.status_code==200 and [v['event'] for v in repeat.json()['result']['receipts']]==[v['event'] for v in receipts]
                assert [v['delivery']['acked_through'] for v in repeat.json()['result']['receipts']]==[end-1]*size
                edited=rows[:-1]+[rows[-1]|{'text':'Changed immutable source'}]
                assert (await send(size,edited)).status_code!=200
                # The existing exact-pair routine cannot claim a pair from a reused session.
                # Probe while that cohort is the latest batch, not just after queue growth.
                if size==2:
                    assert [row['role'] for row in rows]==['user','assistant']
                    assert _sql(pg['capture'],f'SELECT {schema}.next_current_attributed_session(%s,%s)',(SESSION,SCOPE))==(None,)
                    assert _sql(pg['capture'],f'SELECT * FROM {schema}.claim_current_attributed_group(%s,120)',(batch(size),)) is None
                ids.append(batch(size))
                pos=end
    assert _sql(pg['capture'],f'SELECT {schema}.next_current_attributed_session(%s,%s)',(SESSION,SCOPE))==(None,)
    assert all(_sql(pg['capture'],f'SELECT * FROM {schema}.claim_current_attributed_group(%s,120)',(i,)) is None for i in ids)
    print(json.dumps(dict(stage='test',native_batch_sizes=list(SIZES),owner_bound_atomic_intake=pos-1,
                malformed_forged_and_chronology_denied=True,ack_replay_exact=True,reused_session_pair_held=True,worker_ineligible=True,model_calls=0)))
if __name__=='__main__': asyncio.run(proof())
