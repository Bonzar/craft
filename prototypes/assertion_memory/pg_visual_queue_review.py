"""Disconnected review composition for the existing owner browser source queue."""
import asyncio
from contextlib import closing
import json
import re
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from .browser_api.app import Boundary,capabilities,error_response,session
from .browser_api.browser_owner_api import BrowserOwnerAPI
from .browser_api.common import APIError
from .browser_listener import browser_listener
from .processing_control import Conflict
from .queue_parallelism import MAXIMUMS, validate_limits
from uuid import uuid4

ORDER={'running':0,'ready':1,'delayed':2,'waiting_origin':3,'paused':4,'expired':5}
SOURCE='source'


class PGSourceOnlyReview:
    def __init__(self,connect,schema,*,stage,scope,session_id,identity,additional_scopes=()):
        if stage!='test' or not re.fullmatch('[a-z_][a-z0-9_]{0,57}_test',schema):
            raise ValueError('explicit isolated PostgreSQL visual stage required')
        if not all(type(x) is str and x and len(x)<=200 and x.isprintable() for x in (scope,session_id)):
            raise ValueError('explicit scoped PostgreSQL visual authority required')
        if not callable(connect) or type(identity) is not tuple or len(identity)!=2:
            raise ValueError('protected release identity required')
        self.connect,self.schema,self.scope,self.sid,self.identity=connect,schema,scope,session_id,identity
        self.scopes=((session_id,scope),*additional_scopes)

    def sync_generation(self):
        with closing(self.connect()) as db,db.cursor() as c:
            c.execute('SET default_transaction_read_only=on')
            c.execute(f'SELECT g.revision FROM {self.schema}.memory_database_clear_state g '
                      f'WHERE g.singleton=1 AND NOT EXISTS(SELECT 1 FROM {self.schema}.memory_database_clear_cutover)')
            row=c.fetchone()
        if row is None:raise APIError('queue_unavailable','PostgreSQL generation unavailable',503)
        return row[0]

    def generation_matches(self,expected):
        return self.sync_generation()==expected

    def snapshot(self,*,limit,offset,scope_filter=None):
        if type(limit) is not int or not 1<=limit<=50 or type(offset) is not int or not 0<=offset<=1000000:
            raise ValueError('invalid private queue page')
        try:
            with closing(self.connect()) as db,db.cursor() as c:
                c.execute('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
                c.execute("SET LOCAL statement_timeout='1500ms'")
                c.execute(f'SELECT * FROM {self.schema}.read_private_queue_card_control()')
                paused,revision,stamp=c.fetchone()
                scopes = [pair for pair in self.scopes if scope_filter is None or pair[1] == scope_filter]
                sessions, scope_keys = zip(*scopes) if scopes else ((), ())
                state_order = "CASE status " + " ".join(
                    f"WHEN '{status}' THEN {order}" for status,order in ORDER.items()) + " END"
                order = f'{state_order},coalesce(ordinal,0),available_at,id COLLATE "C"'
                c.execute(f"""
                    WITH cards AS MATERIALIZED (
                        SELECT lane.session_id,lane.scope,card.*,
                               count(*) OVER (PARTITION BY lane.session_id,lane.scope) AS scope_count
                        FROM unnest(%s::text[],%s::text[]) AS lane(session_id,scope)
                        CROSS JOIN LATERAL {self.schema}.read_private_queue_cards(lane.session_id,lane.scope,%s) card
                    ), page AS (
                        SELECT session_id,id,status,phase,available_at,body_text,member_id,
                               count(*) FILTER (WHERE status='ready') OVER (ORDER BY {order}) AS ready_rank,
                               row_number() OVER (ORDER BY {order}) AS row_number
                        FROM cards ORDER BY {order} LIMIT %s OFFSET %s
                    ), stats AS (
                        SELECT count(*) AS total,coalesce(bool_and(scope_count<=256 AND
                               body_text IS NOT NULL AND member_id IS NOT NULL AND
                               ({state_order}) IS NOT NULL),true) AS valid FROM cards
                    )
                    SELECT stats.total,stats.valid,page.* FROM stats LEFT JOIN page ON true
                    ORDER BY page.row_number
                """, (list(sessions),list(scope_keys),SOURCE,limit,offset))
                rows = c.fetchall()
                c.execute('ROLLBACK')
            total,valid,*_ = rows[0]
            if not valid:
                raise ValueError('scoped queue card review limit or evidence invalid')
            items = [
                dict(id=key,status=state,phase=phase,available_at=when.isoformat(timespec='microseconds'),
                     member_count=1,session_id=session,members=[dict(id=member,text=body)],
                     position=int(rank) if state=='ready' else None)
                for _,_,session,key,state,phase,when,body,member,rank,_ in rows if key is not None
            ]
        except Exception:
            raise APIError('queue_unavailable','Scoped PostgreSQL source queue unavailable',503) from None
        return dict(stage='test',global_order=False,snapshot_at=stamp.isoformat(timespec='microseconds'),
                    release_version=self.identity[0],release_generation=self.identity[1],
                    processing_control=dict(paused=paused,revision=revision,can_change=False),
                    queues=[dict(id=SOURCE,status='paused' if paused else 'active',ordering='batch_fifo_then_available_at_then_id',
                                 total=total,source_count=total,items=items,
                                 next_offset=offset+limit if offset+limit<total else None)])


class _ReadOnlyOwner(BrowserOwnerAPI):
    def allows(self,request):
        if request.url.path=='/api/v1/capabilities' and request.query_params.getlist('queue_status')!=['1']:
            return False
        return super().allows(request)

    async def snapshot(self,request,limit,offset):
        original=await super().snapshot(request,limit,offset)
        doc=json.loads(original.body)
        doc['capabilities'].update(live=False,standalone_pause=False,queue_processing_policy=False)
        doc['readiness']=[dict(code='private_source_queue_review',message='Only the scoped source queue is available')]
        return JSONResponse(doc)


class PGParallelismOwner:
    """Protected Visual settings boundary; accepts only the stock transport's two actions."""
    def __init__(self,reader,owner_connect):
        if not callable(owner_connect):
            raise ValueError('sealed owner connection required')
        self.reader,self.connect=reader,owner_connect

    def perform(self,action,args):
        schema=self.reader.schema
        if action not in ('parallelism_prepare','parallelism_set'):
            raise APIError('not_found','Unknown API resource',404)
        with self.connect() as db,db.cursor() as c:
            if action=='parallelism_prepare':
                c.execute(f'SELECT * FROM {schema}.read_private_owner_parallelism()')
            else:
                limits=validate_limits(args['limits'])
                c.execute(f'SELECT * FROM {schema}.set_private_owner_parallelism(%s::bigint,%s::bigint,%s::bigint,%s,%s)',
                          (*(limits[k] for k in ('questions','utterances','links')),
                           args['expected_revision'],uuid4().hex))
            row=c.fetchone()
            if row is None:raise Conflict('Verified stage, generation, or queue revision changed')
            q,u,l,rev=row
            return dict(stage='test',revision=rev,limits=dict(questions=q,utterances=u,links=l),maximums=MAXIMUMS)


def review_browser_app(reader,owner,origin,owner_connect=None):
    if type(reader) is not PGSourceOnlyReview or origin!='https://visual.test':
        raise ValueError('isolated review request required')
    def deny(*_,**__):
        raise APIError('not_found','No write routes',404)
    async def rejected(_,exc):
        return error_response(exc)
    parallelism=None if owner_connect is None else PGParallelismOwner(reader,owner_connect)
    browser=_ReadOnlyOwner(stage='test',perform=deny if parallelism is None else parallelism.perform,
                           queue_snapshot=reader.snapshot,dashboard_live=False)
    routes=[] if parallelism is None else [r for r in browser.routes()
                                           if r.name in ('sessions/prepare','sessions')]
    app=Starlette(routes=[Route('/api/v1/session',session,methods=['GET','POST','DELETE']),
                          Route('/api/v1/capabilities',capabilities,methods=['GET']),*routes],
                  middleware=[Middleware(Boundary)],exception_handlers={APIError:rejected})
    app.router.redirect_slashes=False
    app.state.owner=owner
    app.state.manager=reader
    app.state.browser_owner_api=browser
    app.state.public_origin=origin
    app.state.direct_events=None
    return app


async def own_browser_proof():
    """Exercise actual stock HTTP auth/response routes using synthetic fixture data only."""
    import os
    import secrets
    import sys
    from pathlib import Path
    from tempfile import TemporaryDirectory
    import httpx
    from .portable_runtime import Settings
    from .browser_api.auth import OwnerStore, COOKIE
    from .pg_launch_readiness import mounted_connections

    if sys.argv[1:]!=['--disconnected-source-review']:
        raise SystemExit('review just permits an explicit isolated local proof')
    receipt=Settings.load(os.environ,storage_preflight=True)
    if (receipt.get('review_only'),receipt.get('normal_product_admission'),receipt.get('stage'))!=(True,False,'test'):
        raise ValueError('sealed review PG authority required')
    config=json.loads(Path(os.environ['ASSERTION_RUNTIME_CONFIG']).read_text())
    stage=config['stage']
    identity=(os.environ['ASSERTION_RUNTIME_RELEASE'],os.environ['ASSERTION_RUNTIME_GENERATION'])
    mounts=mounted_connections(stage)
    pg_owner=mounts['owner'] if receipt['migration_version']>=71 else None
    reader=PGSourceOnlyReview(mounts['visual'],config['storage']['postgres']['schema'],
                              stage=stage,scope='pg68-owner',session_id='pg68-history',identity=identity)
    with TemporaryDirectory(prefix='pg-owner-auth-') as directory:
        # Temporary stock owner auth store, independent of the PostgreSQL memory.
        password=secrets.token_hex(32)
        owner=OwnerStore(directory,password)
        app=review_browser_app(reader,owner,config['public_origin'],pg_owner)
        async with browser_listener(app,config['browser_port']):
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{config['browser_port']}",trust_env=False) as c:
                endpoint='/api/v1/capabilities?queue_status=1'
                assert (await c.get(endpoint)).status_code==401
                assert (await c.post('/api/v1/session',json={'password':password})).status_code==403
                assert (await c.post('/api/v1/session',headers={'Origin':'https://foreign.test'},json={'password':password})).status_code==403
                login=await c.post('/api/v1/session',headers={'Origin':config['public_origin']},json={'password':password})
                assert login.status_code==200 and login.cookies[COOKIE]
                assert all(flag in login.headers['set-cookie'] for flag in ('HttpOnly','SameSite=strict','Secure'))
                # Browser TLS terminates before the stock loopback ASGI listener.
                # Present the secure cookie exactly as that trusted proxy would.
                c.headers['Cookie']=f'{COOKIE}={login.cookies[COOKIE]}'
                good=await c.get(endpoint,headers={'Origin':config['public_origin']})
                assert good.status_code==200,good.status_code
                view=good.json()
                assert (view['stage'],view['release_version'],view['release_generation'])==('test',*identity)
                assert not view['processing_control']['can_change'] and not view['capabilities']['standalone_pause']
                assert len(view['queues'])==1
                lane,=view['queues']; item,=lane['items']
                assert (lane['id'],lane['total'],lane['source_count'],item['member_count'])==('source',1,1,1)
                assert item['session_id']=='pg68-history' and item['members'][0]['text']=='Visible isolated queue card.'
                assert (await c.get(endpoint+'&offset=1')).json()['queues'][0]['items']==[]
                assert (await c.get(endpoint+'&scope=pg61-owner')).status_code==400
                assert (await c.get(endpoint,headers={'X-Memory-Lane':'prod'})).status_code==403
                assert (await c.put('/api/v1/processing/pause',json={'paused':True})).status_code==404
                for path in ('/api/v1/graph','/memory','/memory-api-test','/api/v1/capabilities'):
                    assert (await c.get(path)).status_code==404
                owner_settings=False
                if pg_owner is not None:
                    path='/api/v1/processing/sessions'
                    h={'Origin':config['public_origin']}
                    fmt={'format':'parallelism-v1'}
                    async def prep():
                        ans=await c.post(path+'/prepare',headers=h,json=fmt)
                        assert ans.status_code==200,ans.status_code
                        return ans.json()
                    old=await prep()
                    stale=await prep()
                    assert [old['limits'][k] for k in ('questions','utterances','links')]==[50,50,50]
                    assert old['maximums']==MAXIMUMS
                    values=dict(questions=53,utterances=54,links=55)
                    update=dict(limits=values,stage='test',expected_revision=old['revision'])
                    auth={**h,'x-csrf-token':old['csrf_token']}
                    assert (await c.put(path,headers=h,json=update)).status_code==403
                    assert (await c.put(path,headers={**auth,'Origin':'https://foreign.test'},json=update)).status_code==403
                    assert (await c.put(path,headers=auth,json={**update,'stage':'prod'})).status_code==409
                    assert (await c.put(path,headers=auth,json={**update,'limits':{**values,'links':True}})).status_code==400
                    assert (await c.post(path+'/prepare',headers=h,json={})).status_code==404
                    good=await c.put(path,headers=auth,json=update)
                    assert good.status_code==200,good.status_code
                    assert good.json()['limits']==values
                    assert (await c.put(path,headers=auth,json=update)).status_code==403
                    assert (await c.put(path,headers={**h,'x-csrf-token':stale['csrf_token']},json=update)).status_code==409
                    new=await prep()
                    assert new['revision']==good.json()['revision'] and new['limits']==values
                    restore=await c.put(path,headers={**h,'x-csrf-token':new['csrf_token']},
                                        json=dict(limits=old['limits'],stage='test',expected_revision=new['revision']))
                    assert restore.status_code==200 and restore.json()['limits']==old['limits']
                    owner_settings=True
                dead=await c.delete('/api/v1/session',headers={'Origin':config['public_origin'],'x-csrf-token':login.json()['csrf_token']})
                assert dead.status_code==200 and (await c.get(endpoint)).status_code==401
                if owner_settings:
                    assert (await c.post(path+'/prepare',headers=h,json=fmt)).status_code==401
                print(json.dumps(dict(stage='test',release=identity[0],generation=identity[1],
                                      source_batches=1,source_members=1,other_scopes_denied=True,
                                      unrelated_writes_denied=True,stock_owner_parallelism_http=owner_settings)))


if __name__=='__main__':
    asyncio.run(own_browser_proof())
