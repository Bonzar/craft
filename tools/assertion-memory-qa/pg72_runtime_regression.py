"""Exercise the portable entrypoint in an isolated PostgreSQL test container."""
import argparse
import asyncio
from contextlib import nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from uuid import uuid4


def fixture(mode):
    run = os.environ.get('ASSERTION_PG72_FIXTURE_RUN','local')
    if not re.fullmatch('[a-z0-9-]{1,24}', run):
        raise ValueError('invalid synthetic fixture run label')
    lane = f'synthetic-pg72-launch-{run}-{mode}'
    return dict(session=lane, scope=lane + '-owner', stream=lane + '-stream', epoch=lane + '-epoch',
                bearer=sha256(lane.encode()).hexdigest())


def setup(mode, action):
    lane = fixture(mode)
    user = 'source fixture'
    assistant = 'assistant:fixture'
    fingerprint = sha256(lane['bearer'].encode()).hexdigest()
    if action == 'config':
        print(json.dumps(dict(stage='test', state_directory='/tmp/pg72-isolated-state',
            public_origin='https://visual.test',browser_port=8891,private_port=8893,
            service={'provider':'none'}, pg_isolated_scope=dict(mode=mode,session=lane['session'],
                scope=lane['scope'],fingerprint=fingerprint),
            storage=dict(version=2,backend='postgresql',postgres=dict(stage='test',schema='pg72_data_test',
                schema_version=1,adapter_version='base-pg-core-contract-v1',migration_version=72)))))
        return
    if mode == 'extra_scope':
        lane['bearer'] = fixture('legacy_pair')['bearer']
        fingerprint = sha256(lane['bearer'].encode()).hexdigest()
    selector = sha256(f'base-machine-grant-v1:test:{fingerprint}'.encode()).hexdigest()
    session, scope, stream, epoch = (lane[key] for key in ('session','scope','stream','epoch'))
    print(f"""
BEGIN;
SET LOCAL ROLE pg72_setup_test;
INSERT INTO pg72_data_test.memory_ingest_streams(stream_id,producer_id,session_id,epoch)
 VALUES('{stream}','isolated-regression','{session}','{epoch}');
INSERT INTO pg72_data_test.memory_ingest_principal_grants VALUES
 ('test','{selector}','isolated-regression','{session}','{stream}','{epoch}',true);
INSERT INTO pg72_data_test.memory_review_single_lane VALUES('{selector}','{session}','{scope}');
INSERT INTO pg72_data_test.memory_private_attribution_grants VALUES
 ('test','{selector}','{stream}','{epoch}','user','{user}','capture://isolated/user',true),
 ('test','{selector}','{stream}','{epoch}','assistant','{assistant}','capture://isolated/assistant',true);
COMMIT;
""")


class ScriptedCapture:
    def construct(self, envelope):
        sources, = json.loads(envelope.payload)['slots'].values()
        assert [row['origin']['role'] for row in sources] == ['user', 'assistant']
        return {'thoughts': [
            {'text':'The kettle is green.','question':None,'support_fragments':[0]},
            {'text':'The stool is blue.','question':None,'support_fragments':[2,1]},
        ], 'needs_detail':None}

    def verify(self, _packet, offered, **_):
        assert [index for index, _ in offered] == [0,1]
        return ()

    def source_coverage(self, _packet, _accepted, options):
        assert list(options) == [0,1,2]
        return []


async def verify(mode, owner_password):
    import httpx
    from prototypes.assertion_memory.pg_launch_readiness import mounted_connections
    from prototypes.assertion_memory.pg_stock_intake_review import _sql

    lane = fixture(mode)
    batch = sha256(lane['session'].encode()).hexdigest()
    messages = [dict(session_id=lane['session'],scope=lane['scope'],message_id=f'launch-{index}',
                    actor_id=actor,role=role,text=text,source='capture://isolated/'+role,position=index,
                    source_message_at=f'2035-04-02T00:00:0{index}+00:00',timezone='UTC',
                    delivery=dict(stream_id=lane['stream'],epoch=lane['epoch'],seq=index))
                for index,(actor,role,text) in enumerate((
                    ('source fixture','user','The kettle is green.\nThe stool is blue.'),
                    ('assistant:fixture','assistant','The stool is blue.')),1)]
    async with httpx.AsyncClient(base_url='http://127.0.0.1:8893',trust_env=False,timeout=5) as client:
        async def post(op, args, expected=None, *, bearer=lane['bearer']):
            body = dict(request_id=str(uuid4()),operation=op,arguments=args)
            if expected is not None:
                body['expected'] = expected
            return await client.post('/memory-api-test',json=body,headers={'Authorization':'Bearer '+bearer})
        async with asyncio.timeout(15):
            while True:
                try:
                    catalog = await post('catalog', {})
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(.05)
        catalog.raise_for_status()
        assert (await post('catalog',{},bearer='0'*64)).status_code == 401
        expected = {key:catalog.json()[key] for key in ('release','generation','catalog_sha256')}
        request = dict(batch_id=batch,messages=messages)
        assert (await post('memory_capture_batch',request,expected|{'generation':'0'*64})).status_code == 409
        submitted = await post('memory_capture_batch',request,expected)
        submitted.raise_for_status()
        events = submitted.json()['result']['receipts']
        assert [item['delivery']['acked_through'] for item in events] == [1,2]
        repeated = await post('memory_capture_batch',request,expected)
        repeated.raise_for_status()
        assert [item['event'] for item in repeated.json()['result']['receipts']] == [item['event'] for item in events]

    async with httpx.AsyncClient(base_url='http://127.0.0.1:8891',trust_env=False,timeout=5) as client:
        url = '/api/v1/capabilities?queue_status=1'
        assert (await client.get(url)).status_code == 401
        headers = {'Origin':'https://visual.test'}
        owner = await client.post('/api/v1/session',headers=headers,json={'password':owner_password})
        owner.raise_for_status()
        headers['Cookie'] = 'gv_session=' + owner.cookies['gv_session']
        assert (await client.get(url,headers=headers)).status_code == 200

    roles = mounted_connections('test',unix_only=True)
    schema = 'pg72_data_test'
    terminal = []
    if mode == 'legacy_pair':
        async with asyncio.timeout(18):
            while not terminal:
                terminal = await asyncio.to_thread(_sql,roles['capture'],
                      f'SELECT * FROM {schema}.scoped_attributed_terminal_receipt(%s,%s,%s)',
                      (batch,lane['session'],lane['scope']), True)
                if not terminal:
                    await asyncio.sleep(.05)
        assert [(row[2],row[3],row[4]) for row in terminal] == [('user','completed',1),('assistant','completed',1)]
    else:
        assert _sql(roles['capture'],f'SELECT {schema}.next_current_attributed_session(%s,%s)',
                    (lane['session'],lane['scope'])) == (None,)
        assert _sql(roles['capture'],f'SELECT * FROM {schema}.claim_current_attributed_group(%s,120)',(batch,)) is None
    assert not (Path('/tmp/pg72-isolated-state')/'memory.sqlite3').exists()
    print(json.dumps(dict(mode=mode,generation=expected['generation'],acks=[1,2],same_receipts=True,
                          visual_owner_authenticated=True,postgres_terminal_members=len(terminal),
                          old_worker_denied_held_pair=mode=='variable_held', sqlite_memory_file=False,
                          provider='scripted' if mode=='legacy_pair' else 'none')))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('config','seed','start-scripted','verify'))
    parser.add_argument('mode',choices=('legacy_pair','variable_held','extra_scope'))
    args = parser.parse_args()
    if args.action in ('config','seed'):
        setup(args.mode,args.action)
    elif args.action == 'start-scripted':
        from prototypes.assertion_memory.portable_runtime import main
        if args.mode != 'legacy_pair':
            parser.error('scripted provider is only used for the legacy worker regression')
        main(isolated_postgres=True,_fixture_cycle=lambda: nullcontext(ScriptedCapture()))
    else:
        asyncio.run(verify(args.mode,os.environ['ASSERTION_FIXTURE_OWNER_PASSWORD']))
