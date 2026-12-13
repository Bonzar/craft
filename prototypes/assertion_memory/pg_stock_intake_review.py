"""Review-only composition of the native scoped machine intake and queue worker."""
import asyncio
from contextlib import closing
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
import json
import re
from uuid import uuid4

from .capture import RawEvent
from .capture_batch import _API_AUTHORIZED,validated_batch_material
from .operation_registry import OperationRegistry
from .mcp_server import _register_read_tools, _register_write_tools
from .pg_current_attributed_worker import run_attributed_group
from .queue import _identity
from .service import _event_descriptor,_payload_fingerprint
from .source_context import FIELD as SOURCE_CONTEXT, validate as validate_source_context
from .source_message_clock import FIELDS,normalize

_BATCH='memory_capture_batch'
_QUERY='memory_query'
_FIELDS=('session_id','message_id','actor_id','role','text','source','scope')
_CLOCKS={'source_message_at','source_message_clock_basis','timezone','position'}
_PRINCIPAL=ContextVar('review_pg_verified_principal',default=None)


def _sql(connect,statement,args=(),fetchall=False):
    with closing(connect()) as db,db.cursor() as c:
        if not db.autocommit:raise ValueError('protected native PostgreSQL role connection required')
        c.execute(statement,args)
        return c.fetchall() if fetchall else c.fetchone()


def _pack(row,batch,*,allow_unknown_clock=False):
    body={key:row[key] for key in _FIELDS}
    if any(type(v) is not str or not v or (len(v)>2048 if k!='text' else len(v)>1_000_000)
           for k,v in body.items()):
        raise ValueError('invalid exact source member')
    offset=row.get('position')
    if offset is not None and (type(offset) is not int or offset<0):raise ValueError('invalid source position')
    ts=row.get('source_message_at')
    metadata=dict(capture_batch_id=batch)
    if ts is not None or not allow_unknown_clock:
        if type(ts) is not str:raise ValueError('authoritative source clock claim required')
        basis=row.get('source_message_clock_basis') or {'kind':'producer','field':'source_message_at','value':ts,
              'source':row['source'],'message_id':row['message_id']}
        if type(basis) is not dict or basis.get('kind')!='producer' or basis.get('message_id',row['message_id'])!=row['message_id']:
            raise ValueError('source clock does not refer to exact member')
        metadata.update(source_message_at=ts,source_message_clock_basis=basis)
    elif row.get('source_message_clock_basis') is not None:
        raise ValueError('source clock basis requires an explicit timestamp')
    if 'timezone' in row:metadata['timezone']=row['timezone']
    metadata=normalize(metadata,source=row['source'])|{'role':row['role'],'message_id':row['message_id']}
    values=[row[k] for k in ('session_id','message_id','actor_id','text','source','scope','role')]+[offset]
    clock={key:metadata[key] for key in (*FIELDS,'timezone','artifact_refs') if key in metadata}
    if SOURCE_CONTEXT in row:
        context=validate_source_context(row[SOURCE_CONTEXT])
        metadata[SOURCE_CONTEXT]=context
        clock[SOURCE_CONTEXT]=context
    fingerprint='source-clock-v1:'+json.dumps({'base':_payload_fingerprint(json.dumps(values,ensure_ascii=False)),
          'clock':_payload_fingerprint(json.dumps(clock,ensure_ascii=False,sort_keys=True))},sort_keys=True)
    ident=_identity('event',row['session_id'],row['message_id'],row['text'],row['actor_id'],row['message_id'])
    return dict(event_id=ident,fingerprint=fingerprint,metadata=metadata,position=offset,message=body)


@dataclass(frozen=True)
class ProtectedPGAttributedReview:
    schema:str
    capture_connect:object
    cycle:object
    session_id:str
    scope:str
    diagnostics: list | None = field(default=None, compare=False, repr=False)

    def __post_init__(self):
        if not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',self.schema) or not self.session_id or not self.scope or not callable(self.cycle):
            raise ValueError('exact protected attributed worker required')

    def step(self,is_pausing):
        if is_pausing():return False
        row=_sql(self.capture_connect,f'SELECT {self.schema}.next_current_attributed_session(%s,%s)',(self.session_id,self.scope))
        if row is None or row[0] is None or is_pausing():return False
        return run_attributed_group(self.capture_connect,self.schema,row[0],self.cycle,
                                    diagnostics=self.diagnostics)=='committed'


class _ScopedOperations:
    def __init__(self, capture, query=None):
        self.registry = OperationRegistry()
        _register_write_tools(self.registry, None, None, False, _private_pg_capture=capture)
        self.names = {_BATCH}
        if query is not None:
            _register_read_tools(self.registry, None, None, query_jobs=query)
            self.names.add(_QUERY)

    def descriptors(self):
        return {name: descriptor for name, descriptor in self.registry.descriptors().items()
                if name in self.names}

    async def invoke(self, name, args):
        if name not in self.names:
            raise PermissionError('operation outside isolated review')
        return await self.registry.invoke(name, args)


def scoped_query_selector(principal, session, scope):
    """Derive a distinct grant key for an exact pair without changing its IDs."""
    material = json.dumps(['base-scoped-query-v1', principal, session, scope],
                          ensure_ascii=False,separators=(',', ':')).encode('utf-8')
    return sha256(material).hexdigest()


class ScopedPGQueryJobs:
    def __init__(self, issuer, schema, scopes, primary_scope=None):
        self.issuer = issuer
        self.schema = schema
        self.scopes = scopes
        self.primary_scope = primary_scope
        if primary_scope is not None and primary_scope not in scopes:
            raise ValueError('primary query scope is outside attested scopes')

    def selectors(self, principal):
        return [self.selector(principal,pair) for pair in self.scopes]

    def selector(self, principal, pair):
        if len(self.scopes) == 1 or pair == self.primary_scope:
            return principal
        return scoped_query_selector(principal,*pair)

    async def __call__(self, *, query, scope, request_session_id, query_job_id,
                       query_request_id, valid_as_of, recorded_as_of):
        principal = _PRINCIPAL.get()
        if not principal:
            raise PermissionError('authenticated query principal required')
        if valid_as_of is not None or recorded_as_of is not None:
            raise ValueError('current scoped queries only')
        selector = None
        if query_job_id is None:
            pair = (request_session_id, scope)
            if pair not in self.scopes:
                raise PermissionError('explicit admitted query scope required')
            selector = self.selector(principal,pair)
            wire = json.dumps(dict(query=query, scope=scope, request_session_id=request_session_id),
                              sort_keys=True, separators=(',', ':'))
            admitted = await asyncio.to_thread(
                _sql, self.issuer, f'SELECT {self.schema}.admit_scoped_query(%s,%s,%s)',
                (selector, wire, uuid4().hex if query_request_id is None else query_request_id))
            if not admitted or admitted[0] is None:
                raise PermissionError('scoped query admission refused')
            query_job_id, = admitted
        elif any(value is not None for value in (query, scope, request_session_id, query_request_id)):
            raise ValueError('poll with only query_job_id')
        if not re.fullmatch('[a-f0-9]{32}', query_job_id):
            raise ValueError('invalid query job ID')
        if selector is not None or len(self.scopes) == 1:
            row = await asyncio.to_thread(_sql, self.issuer,
                f'SELECT * FROM {self.schema}.read_scoped_query(%s,%s)', (selector or principal, query_job_id))
        else:
            selectors = self.selectors(principal)
            row = await asyncio.to_thread(_sql, self.issuer,
                f'''SELECT job.* FROM unnest(%s::text[]) AS allowed(selector)
                    CROSS JOIN LATERAL {self.schema}.read_scoped_query(allowed.selector,%s) job''',
                (selectors, query_job_id))
        if row is None:
            return dict(query_job_id=query_job_id, query_state='not_found', answer_accepted=False)
        state, payload = row
        result = dict(query_job_id=query_job_id, query_state=state, answer_accepted=False)
        if state in ('queued', 'running'):
            return dict(result, query_poll_after_ms=1000)
        body = json.loads(payload) if payload is not None else {}
        return {'answer_accepted': False, **body, 'query_job_id': query_job_id, 'query_state': state}



def make_bound_review(relay, *, stage, schema, issuer, exact_scope, identity, machine_resolver,
                      variable_held=False, query_issuer=None, primary_query_scope=None):
    if stage!='test' or not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',schema) or not callable(machine_resolver):
        raise ValueError('protected TEST-only machine review required')
    scopes=exact_scope if type(exact_scope) is frozenset else frozenset((exact_scope,))
    if not scopes or not all(type(pair) is tuple and len(pair)==2 and all(type(x) is str and x for x in pair) for pair in scopes):
        raise ValueError('exact protected source lane set required')
    def submit(batch,messages):
        (session,scope,stream,epoch,seq,members,request)=validated_batch_material(batch,messages)
        who=_PRINCIPAL.get()
        if not who or not _API_AUTHORIZED.get() or (session,scope) not in scopes:
            raise PermissionError('authenticated exact source window required')
        supported_pair=[r['role'] for r in messages]==['user','assistant']
        allowed = set(_FIELDS) | _CLOCKS | {'delivery'}
        if variable_held:
            allowed.add(SOURCE_CONTEXT)
        if (not variable_held and not supported_pair) or any(set(row) - allowed for row in messages):
            raise PermissionError('outside reviewed attributed intake shape')
        outbound=[_pack(row,batch) for row in messages]
        all_positions=[row['position'] for row in outbound if row['position'] is not None]
        if variable_held and any(left>=right for left,right in zip(all_positions,all_positions[1:])):
            raise ValueError('source positions are not chronological')
        # Even pair-shaped variable batches can belong to a reused session, for which the
        # old isolated pair worker is not authorized. No variable shape may wake it.
        routine=('admit_current_attributed_variable_held' if variable_held else
                 'admit_private_routable_attributed_envelope')
        result=_sql(issuer,f'SELECT {schema}.{routine}(%s,%s,%s,%s,%s::bigint,%s,%s,%s::jsonb)',
                    (who,batch,stream,epoch,seq,members,request,json.dumps(outbound,ensure_ascii=False)))
        if result is None or result[0] is None:
            raise PermissionError('attributed stream authority refused')
        admitted=result[0]
        return {'batch_id':batch,'receipts':[{'event':_event_descriptor(RawEvent(**dict(body,metadata=json.loads(body['metadata'])))),
            'delivery':{'stream_id':stream,'epoch':epoch,
             'acked_through':admitted['acked_through'] if admitted['replayed'] else seq+i}}
            for i,body in enumerate(admitted['events'])]}
    query = ScopedPGQueryJobs(query_issuer, schema, scopes, primary_query_scope) if query_issuer is not None else None
    operations = _ScopedOperations(submit, query)
    catalog_object = {'tools': {
        name: dict(canonicalInputSchema=descriptor['inputSchema'], description=descriptor['description'],
                   readOnlyHint=False, capability_projections={})
        for name, descriptor in operations.descriptors().items()
    }}
    base = relay.make_app({'lane':stage, 'enabled_capabilities':['baseline_read'], 'base_release':identity[0],
                           'require_catalog_identity':True, 'durable_query_jobs':query is not None},
                          dict(catalog=catalog_object, catalog_sha256=relay.digest(catalog_object)),
                          None, lambda:identity, operations=operations, machine_resolver=machine_resolver)
    async def protected(scope,receive,send):
        # Reuse the stock authenticator and revalidate again in the original relay.
        # SQL still owns independently provisioned actor/session/grant decisions.
        auth=[v for k,v in scope.get('headers',()) if k.lower()==b'authorization']
        if scope.get('path')!='/memory-api-test' or len(auth)!=1 or not await asyncio.to_thread(
             relay.authorized_machine_request,auth[0],(),machine_resolver):
            return await base(scope,receive,send)
        fingerprint=sha256(auth[0][7:]).hexdigest()
        token=_PRINCIPAL.set(sha256(('base-machine-grant-v1:test:'+fingerprint).encode()).hexdigest())
        try:
            return await base(scope,receive,send)
        finally:
            _PRINCIPAL.reset(token)
    return protected


async def exact_transport_proof():
    import importlib
    import os
    import sys
    from contextlib import nullcontext
    from pathlib import Path
    from uuid import uuid4
    import httpx
    from .browser_listener import browser_listener
    from .capture_batch import run_next
    from .pg_launch_readiness import mounted_connections
    from .portable_runtime import Settings
    from .pg_sealed_profile import PACKAGE

    if sys.argv[1:]!=['--disconnected-machine-batch-review']:
        raise SystemExit('explicit disconnected machine intake fixture required')
    preflight=Settings.load(os.environ,storage_preflight=True)
    if (preflight.get('review_only'),preflight.get('normal_product_admission'),preflight.get('migration_version'))!=(True,False,72):
        raise ValueError('isolated immutable PG70 authority required')
    tools=PACKAGE/'tools/assertion-memory-hosted-mcp'
    sys.path.insert(0,str(tools))
    relay=importlib.import_module('vm_relay')
    if Path(relay.__file__).resolve()!=tools/'vm_relay.py':
        raise ValueError('expected exact official relay module')
    cfg=json.loads(Path(os.environ['ASSERTION_RUNTIME_CONFIG']).read_text()); schema=cfg['storage']['postgres']['schema']
    pg=mounted_connections('test')
    identity=(os.environ['ASSERTION_RUNTIME_RELEASE'],os.environ['ASSERTION_RUNTIME_GENERATION'])
    key=sha256(b'disconnected-pg69-synthetic-machine-key').hexdigest()
    secondary=sha256(b'disconnected-pg69-synthetic-other-key').hexdigest()
    tag=lambda k:sha256(k.encode()).hexdigest()
    active=[tag(key),tag(secondary)]
    session,scope='pg69-native-mixed','pg69-owner'
    rr=make_bound_review(relay,stage='test',schema=schema,issuer=pg['capture_issuer'],
                         exact_scope=(session,scope),identity=identity,machine_resolver=lambda:tuple(active))
    machine=f"http://127.0.0.1:{cfg['private_port']}"
    draft_calls=[]
    class ReviewCycle:
        # Scripted provider replies for exact synthetic evidence; genuine native processing.
        def construct(self,envelope):
            records=next(iter(json.loads(envelope.payload)['slots'].values()))
            assert [(row['origin']['role'],row['origin']['actor']) for row in records]==[('user','Vlad fixture'),('assistant','assistant:fixture')]
            draft_calls.append('construct')
            return dict(thoughts=[dict(text='The kettle is green.',question=None,support_fragments=[0]),
                                  dict(text='The stool is blue.',question=None,support_fragments=[2,1])],needs_detail=None)
        def verify(self,_packet,offered,**_kw):
            assert [i for i,_ in offered]==[0,1]
            draft_calls.append('verify');return ()
        def source_coverage(self,_packet,_accepted,options):
            assert list(options)==[0,1,2]
            draft_calls.append('coverage');return []
    worker=ProtectedPGAttributedReview(schema,pg['capture'],lambda:nullcontext(ReviewCycle()),session,scope)
    actors=('Vlad fixture','assistant:fixture')
    roles=('user','assistant')
    bodies=('The kettle is green.\nThe stool is blue.','The stool is blue.')
    messages=[dict(session_id=session,scope=scope,message_id=f'pg69-{i}',actor_id=actor,role=role,text=text,
                   source='capture://pg69/'+role,position=i+1,source_message_at=f'2032-04-10T13:40:0{i}+03:00',
                   timezone='Europe/Moscow',delivery=dict(stream_id='pg69-native-stream',epoch='pg69-native-epoch',seq=i+1))
              for i,(actor,role,text) in enumerate(zip(actors,roles,bodies))]
    batch=sha256(b'pg69-native-http-batch').hexdigest()
    async with browser_listener(rr,cfg['private_port']):
        async with httpx.AsyncClient(base_url=machine,trust_env=False) as c:
            async def ask(operation='catalog',arguments=None,expected=None,secret=key,path='/memory-api-test'):
                wire=dict(request_id=str(uuid4()),operation=operation,arguments=arguments or {})
                if expected is not None:wire['expected']=expected
                return await c.post(path,json=wire,headers={'Authorization':'Bearer '+secret})
            assert (await ask(secret='0'*64)).status_code==401
            assert (await ask(path='/memory-api-prod')).status_code==404
            catalog=(await ask()).json()
            assert [t['name'] for t in catalog['tools']]==[_BATCH]
            chosen={k:catalog[k] for k in ('release','generation','catalog_sha256')}
            assert (chosen['release'],chosen['generation'])==identity
            assert (await ask('memory_query',{'query':'not allowed'},chosen)).status_code==400
            rejected=await ask(_BATCH,dict(batch_id=batch,messages=messages),chosen,secondary)
            assert rejected.status_code!=200
            edited=[messages[0],messages[1]|{'actor_id':'forged assistant'}]
            assert (await ask(_BATCH,dict(batch_id=batch,messages=edited),chosen)).status_code!=200
            assert (await ask(_BATCH,dict(batch_id=batch,messages=messages),chosen|{'generation':'0'*64})).status_code==409
            assert await asyncio.to_thread(run_next,None,None,lambda:False,_private_pg_review=worker) is False
            reply=await ask(_BATCH,dict(batch_id=batch,messages=messages),chosen)
            assert reply.status_code==200,reply.text
            result=reply.json()['result']
            assert [row['delivery']['acked_through'] for row in result['receipts']]==[1,2]
            assert await asyncio.to_thread(run_next,None,None,lambda:False,_private_pg_review=worker) is True
            assert await asyncio.to_thread(run_next,None,None,lambda:False,_private_pg_review=worker) is False
            assert draft_calls==['construct','verify','coverage']
            terminal=_sql(pg['capture'],f'SELECT * FROM {schema}.scoped_attributed_terminal_receipt(%s,%s,%s)',
                         (batch,session,scope),fetchall=True)
            assert [(a,r,s,n) for _,a,r,s,n in terminal]==list(zip(actors,roles,['completed']*2,[1,1]))
            assert _sql(pg['capture'],f'SELECT * FROM {schema}.scoped_attributed_terminal_receipt(%s,%s,%s)',
                        (batch,session,'foreign'),fetchall=True)==[]
            repeat=await ask(_BATCH,dict(batch_id=batch,messages=messages),chosen)
            assert repeat.status_code==200
            assert [r['event'] for r in repeat.json()['result']['receipts']]==[r['event'] for r in result['receipts']]
            assert [r['delivery']['acked_through'] for r in repeat.json()['result']['receipts']]==[2,2]
            active.remove(tag(key))
            assert (await ask(_BATCH,dict(batch_id=batch,messages=messages),chosen)).status_code==401
            ids=[row[0] for row in terminal]
            print(json.dumps(dict(stage='test',typed_operation=_BATCH,acks=[1,2],terminal_members=2,
                  source_roles=list(roles),known_thoughts=2,stale_and_foreign_denied=True,role_revocation_denied=True,
                  immutable_receipts=ids)))
if __name__=='__main__':
    asyncio.run(exact_transport_proof())
