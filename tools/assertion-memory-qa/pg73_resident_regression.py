"""Synthetic fixture for signed no-flag startup and resident PostgreSQL queues."""
import argparse
import json
import os
from time import monotonic, sleep
from uuid import uuid4

from pg72_background_regression import (
    BLUE, EPOCH, GREEN, QUESTION, SCHEMA, SCOPE, SESSION, STREAM, ScriptedSources, key, synthetic_group,
)
from prototypes.assertion_memory.pg_current_group_worker import run_group
from prototypes.assertion_memory.pg_launch_readiness import mounted_connections

from contextlib import closing, nullcontext
from hashlib import sha256
import psycopg

DATABASE = 'assertion_pg73_resident_fixture'
SELECTOR = key('pg73-resident-query')
FOREIGN = key('pg73-resident-neighbor')
PRODUCER = key('pg73-resident-producer')
LINK = 'synthetic-pg73-existing-link'
TOKEN = key('pg73-synthetic-machine-token')


def link_payload(source,target):
    return json.dumps(dict(id=LINK,source_id=source,source_version=1,target_id=target,target_version=1,
                           meaning='Preserve this synthetic link across a restart.'),
                      sort_keys=True,separators=(',',':'))


def connection():
    return psycopg.connect(host='/run/pg-fixture',dbname=DATABASE,user='postgres',autocommit=True)


def rights():
    connections = mounted_connections('test',unix_only=True)
    with closing(connections['capture']()) as user:
        assert user.execute('SELECT current_database(),inet_server_addr() IS NULL').fetchone() == (DATABASE,True)
    return connections


def seed():
    roles = rights()
    with connection() as db:
        with db.transaction():
            db.execute('SET LOCAL ROLE pg72_setup_test')
            assert db.execute(f'SELECT count(*) FROM {SCHEMA}.memory_raw_events').fetchone() == (0,)
            db.execute(f'INSERT INTO {SCHEMA}.memory_ingest_streams(stream_id,producer_id,session_id,epoch) '
                       'VALUES(%s,%s,%s,%s)',(STREAM,SESSION,SESSION,EPOCH))
            db.execute(f'INSERT INTO {SCHEMA}.memory_ingest_principal_grants VALUES(%s,%s,%s,%s,%s,%s,true)',
                       ('test',PRODUCER,SESSION,SESSION,STREAM,EPOCH))
            db.execute(f'INSERT INTO {SCHEMA}.memory_review_single_lane VALUES(%s,%s,%s)',(PRODUCER,SESSION,SCOPE))
            db.execute(f'INSERT INTO {SCHEMA}.memory_scoped_query_grants VALUES(%s,%s,%s,%s,true),(%s,%s,%s,%s,true)',
                       (SELECTOR,'test',SESSION,SCOPE,FOREIGN,'test',SESSION,SCOPE+'-foreign'))
        with closing(roles['capture_issuer']()) as issuer:
            batch = synthetic_group(issuer,PRODUCER)
        assert run_group(roles['capture'],SCHEMA,batch,lambda:nullcontext(ScriptedSources()),
                         (lambda *_:dict(action='new',candidate=None,causes=[0]),
                          lambda _:dict(verdict={'decision':'yes'}))) == 'committed'
        ids = [row[0] for row in db.execute(
            f'SELECT thought_id FROM {SCHEMA}.memory_private_capture_thoughts ORDER BY thought_id').fetchall()]
        assert len(ids)==2
        db.execute(f'INSERT INTO {SCHEMA}.memory_thought_links VALUES(%s,%s,1,%s,1,%s)',
                   (LINK,*ids,link_payload(*ids)))
        wire = json.dumps(dict(query=QUESTION,scope=SCOPE,request_session_id=SESSION),sort_keys=True,separators=(',',':'))
        with closing(roles['query_issuer']()) as issuer:
            admit=f'SELECT {SCHEMA}.admit_scoped_query(%s,%s,%s)'
            assert issuer.execute(admit,(SELECTOR,wire,'resident-query')).fetchone()[0]
            assert issuer.execute(admit,(FOREIGN,wire,'resident-neighbor')).fetchone() == (None,)
    return {'graph_links_before':1,'query_jobs_enqueued':1,'maintenance_jobs_enqueued':2}


def scripted_model(request):
    if request.task == 'Check ready thought':
        candidate, = [r['text'] for r in request.records if r.get('role')=='candidate']
        return json.dumps(dict(verdict='ready' if candidate==GREEN else 'build',
                               text='Scoped candidate evaluated.',question=None))
    assert request.task == 'Find useful shared thought question'
    changed, = [r['text'] for r in request.records if r.get('role')=='changed']
    existing, = [r['text'] for r in request.records if r.get('role')=='existing']
    assert {changed,existing}=={GREEN,BLUE}
    return json.dumps(dict(question=None,text='Independent synthetic thoughts.',relations=[],reuse_candidate=None))


def terminal():
    started = monotonic()
    with connection() as db:
        while monotonic()-started<18:
            query, = db.execute(f'SELECT state,result FROM {SCHEMA}.memory_interactive_queries').fetchall()
            work = db.execute(f'SELECT status,completed_version,attempts FROM {SCHEMA}.memory_thought_work '
                              'ORDER BY thought_id').fetchall()
            if query[0]=='completed' and work==[('completed',1,1)]*2:
                break
            sleep(.1)
        else:
            raise AssertionError(f'resident queues did not drain: {query[0]}, {work}')
        assert json.loads(query[1])['answer']==GREEN
        (link,source,source_version,target,target_version,payload), = db.execute(
            f'SELECT id,source_id,source_version,target_id,target_version,payload FROM {SCHEMA}.memory_thought_links').fetchall()
        assert (link,source_version,target_version,payload)==(LINK,1,1,link_payload(source,target))
        assert db.execute(f'SELECT count(*) FROM {SCHEMA}.memory_thought_versions').fetchone()==(2,)
        for lane in ('interactive_query','link'):
            assert db.execute(f'SELECT count(*) FROM {SCHEMA}.memory_{lane}_slots WHERE job_id IS NOT NULL').fetchone()==(0,)
    return {'question_jobs_completed':1,'maintenance_jobs_completed':2,'graph_link_preserved':True,
            'slots_released':True,'extra_versions':0,'elapsed_seconds':round(monotonic()-started,3),
            'model_reply_source':'scripted'}


def config(background):
    return dict(stage='test',state_directory='/run/pg-review-state',public_origin='https://visual.test',
                browser_port=8891,private_port=8893,service={'provider':'none'},pg_launch_admission=True,
                pg_isolated_scope=dict(mode='variable_held',session=SESSION,scope=SCOPE,
                                       fingerprint=sha256(TOKEN.encode()).hexdigest(),background=background),
                storage=dict(version=2,backend='postgresql',postgres=dict(stage='test',schema=SCHEMA,
                             schema_version=1,adapter_version='base-pg-core-contract-v1',migration_version=73)))


def probe():
    import httpx
    started = monotonic()
    while monotonic()-started<12:
        try:
            response=httpx.post('http://127.0.0.1:8893/memory-api-test',trust_env=False,timeout=2,
                       headers={'Authorization':'Bearer '+TOKEN},
                       json=dict(request_id=str(uuid4()),operation='catalog',arguments={}))
            break
        except httpx.ConnectError:
            sleep(.05)
    else:
        raise AssertionError('ordinary entrypoint did not open machine listener')
    response.raise_for_status()
    assert response.json()['generation']==os.environ['ASSERTION_RUNTIME_GENERATION']
    assert httpx.get('http://127.0.0.1:8891/api/v1/capabilities?queue_status=1',trust_env=False).status_code==401
    return {'machine_ready':True,'visual_requires_owner_session':True,'generation':response.json()['generation']}


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('cold-config','resident-config','seed','probe','terminal','start-scripted'))
    options=parser.parse_args()
    if options.action == 'start-scripted':
        from prototypes.assertion_memory.portable_runtime import main
        main(_fixture_model=scripted_model)
    else:
        action={'cold-config':lambda:config(False),'resident-config':lambda:config(True),
                'seed':seed,'probe':probe,'terminal':terminal}[options.action]
        print(json.dumps(action(),sort_keys=True))
