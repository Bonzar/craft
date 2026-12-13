"""Run exact query and consolidation workers on a fresh synthetic PostgreSQL fixture."""
from contextlib import closing, nullcontext
from hashlib import sha256
import json
from time import monotonic
from uuid import uuid4

import psycopg

from prototypes.assertion_memory.capture_batch import validated_batch_material
from prototypes.assertion_memory.pg_current_classification import consolidate_exact
from prototypes.assertion_memory.pg_current_exact_query import run_exact_query
from prototypes.assertion_memory.pg_current_group_worker import run_group
from prototypes.assertion_memory.pg_launch_readiness import mounted_connections
from prototypes.assertion_memory.portable_runtime import Settings
from prototypes.assertion_memory.queue import _identity
from prototypes.assertion_memory.service import _payload_fingerprint

SCHEMA = 'pg72_data_test'
DATABASE = 'assertion_pg72_background_fixture'
SESSION = 'synthetic-pg72-background'
SCOPE = 'synthetic-pg72-background-owner'
STREAM = SESSION + '-stream'
EPOCH = SESSION + '-epoch'
GREEN = 'The kettle is green.'
BLUE = 'The stool is blue.'
QUESTION = 'What color is the kettle?'


def key(value):
    return sha256(value.encode()).hexdigest()


class ScriptedSources:
    def construct(self, envelope):
        records, = json.loads(envelope.payload)['slots'].values()
        assert [row['origin']['actor'] for row in records] == ['first','second']
        return dict(thoughts=[dict(text=text,question=None,support_fragments=[i])
                              for i,text in enumerate((GREEN,BLUE))],needs_detail=None)

    def verify(self, _packet, offered, **_):
        assert [index for index,_ in offered] == [0,1]
        return ()

    def source_coverage(self, _packet, _accepted, options):
        assert list(options) == [0,1]
        return []


def synthetic_group(issuer, producer):
    batch = key('background-direct-source-group')
    native = [dict(session_id=SESSION,scope=SCOPE,message_id=f'background-{i}',actor_id=actor,
                   role='user',source='capture://pg72-background',text=text,
                   delivery=dict(stream_id=STREAM,epoch=EPOCH,seq=i))
              for i,(actor,text) in enumerate((('first',GREEN),('second',BLUE)),1)]
    *_, first, members, request = validated_batch_material(batch,native)
    packed = []
    for row in native:
        event = _identity('event',SESSION,row['message_id'],row['text'],row['actor_id'],row['message_id'])
        message = {name:value for name,value in row.items() if name!='delivery'}
        fingerprint = _payload_fingerprint(json.dumps([row[col] for col in (
            'session_id','message_id','actor_id','text','source','scope','role')]+[None],ensure_ascii=False))
        packed.append(dict(event_id=event,message=message,fingerprint=fingerprint))
    result = issuer.execute(f'SELECT {SCHEMA}.admit_private_capture_envelope('
        '%s,%s,%s,%s,%s::bigint,%s,%s,%s::jsonb)',
        (producer,batch,STREAM,EPOCH,first,members,request,json.dumps(packed))).fetchone()[0]
    assert result['acked_through']==2
    return batch


def verify(environ):
    preflight = Settings.load(environ,storage_preflight=True)
    assert (preflight['stage'],preflight['migration_version'],preflight['review_only']) == ('test',72,True)
    roles = mounted_connections('test',unix_only=True)
    with closing(roles['capture']()) as ordinary:
        assert ordinary.execute('SELECT current_database(), inet_server_addr() IS NULL').fetchone() == (DATABASE,True)
    selector, foreign, producer = map(key,('background-reader','background-foreign-reader','background-producer'))
    with psycopg.connect(host='/run/pg-fixture',dbname=DATABASE,user='postgres',autocommit=True) as db:
        with db.transaction():
            db.execute('SET LOCAL ROLE pg72_setup_test')
            assert db.execute(f'SELECT count(*) FROM {SCHEMA}.memory_raw_events').fetchone() == (0,)
            db.execute(f'INSERT INTO {SCHEMA}.memory_ingest_streams(stream_id,producer_id,session_id,epoch) '
                       'VALUES(%s,%s,%s,%s)',(STREAM,SESSION,SESSION,EPOCH))
            db.execute(f'INSERT INTO {SCHEMA}.memory_ingest_principal_grants VALUES(%s,%s,%s,%s,%s,%s,true)',
                       ('test',producer,SESSION,SESSION,STREAM,EPOCH))
            db.execute(f'INSERT INTO {SCHEMA}.memory_review_single_lane VALUES(%s,%s,%s)',(producer,SESSION,SCOPE))
            db.execute(f'INSERT INTO {SCHEMA}.memory_scoped_query_grants VALUES(%s,%s,%s,%s,true),(%s,%s,%s,%s,true)',
                       (selector,'test',SESSION,SCOPE,foreign,'test',SESSION+'-foreign',SCOPE))
            db.execute(f'GRANT EXECUTE ON FUNCTION {SCHEMA}.commit_current_group(text,text,jsonb,int), '
                       f'{SCHEMA}.block_current_group(text,text,text[],text) TO pg72_capture_test')
            db.execute(f'GRANT EXECUTE ON FUNCTION {SCHEMA}.claim_current_consolidation(text), '
                       f'{SCHEMA}.finish_current_consolidation(text,text,jsonb) TO pg72_maintenance_test')
        started = monotonic()
        with closing(roles['capture_issuer']()) as issuer:
            batch = synthetic_group(issuer,producer)
        status = run_group(roles['capture'],SCHEMA,batch,lambda:nullcontext(ScriptedSources()),
                           (lambda *_:dict(action='new',candidate=None,causes=[0]),
                            lambda _:dict(verdict={'decision':'yes'})))
        assert status == 'committed'
        thoughts = db.execute(f'''SELECT t.thought_id,e.prompt FROM {SCHEMA}.memory_private_capture_thoughts t
            JOIN {SCHEMA}.memory_raw_events e ON e.id=t.event_id WHERE e.session_id=%s''',(SESSION,)).fetchall()
        assert {text for _,text in thoughts} == {GREEN,BLUE}

        def pause(value):
            with closing(roles['owner']()) as owner:
                status,revision = owner.execute(f'SELECT * FROM {SCHEMA}.read_private_owner_pause()').fetchone()
                assert status is not value
                result = owner.execute(f'SELECT * FROM {SCHEMA}.set_private_owner_pause(%s,%s,%s)',
                                       (value,revision,uuid4().hex)).fetchone()
                assert result[0] is value

        def unavailable_model(_):
            raise AssertionError('paused queues must not invoke a model')

        wire = json.dumps(dict(query=QUESTION,scope=SCOPE,request_session_id=SESSION),sort_keys=True,separators=(',',':'))
        with closing(roles['query_issuer']()) as issuer:
            admit = f'SELECT {SCHEMA}.admit_scoped_query(%s,%s,%s)'
            read = f'SELECT * FROM {SCHEMA}.read_scoped_query(%s,%s)'
            job, = issuer.execute(admit,(selector,wire,'background-query')).fetchone()
            assert job
            assert issuer.execute(admit,(foreign,wire,'background-foreign')).fetchone() == (None,)
            assert issuer.execute(read,(foreign,job)).fetchone() is None
            pause(True)
            try:
                assert run_exact_query(roles['query'],SCHEMA,job,unavailable_model) == 'not_claimed'
                assert consolidate_exact(roles['maintenance'],SCHEMA,thoughts[0][0],unavailable_model) == 'not_claimed'
                assert issuer.execute(read,(selector,job)).fetchone() == ('queued',None)
            finally:
                pause(False)
            query_calls = []
            def query_model(request):
                assert request.task == 'Check ready thought'
                candidate, = [r['text'] for r in request.records if r.get('role')=='candidate']
                query_calls.append(candidate)
                return json.dumps(dict(verdict='ready' if candidate==GREEN else 'build',
                                       text='Scoped candidate evaluated.',question=None))
            assert run_exact_query(roles['query'],SCHEMA,job,query_model) == 'completed'
            assert run_exact_query(roles['query'],SCHEMA,job,query_model) == 'not_claimed'
            assert sorted(query_calls) == sorted((GREEN,BLUE))
            state, result = issuer.execute(read,(selector,job)).fetchone()
            assert state=='completed' and json.loads(result)['answer']==GREEN
            assert issuer.execute(admit,(selector,wire,'background-query')).fetchone() == (job,)
        assert db.execute(f'SELECT count(*) FROM {SCHEMA}.memory_interactive_query_slots WHERE job_id=%s',(job,)).fetchone() == (0,)

        maintenance_calls = []
        def maintenance_model(request):
            assert request.task == 'Find useful shared thought question'
            changed, = [r['text'] for r in request.records if r.get('role')=='changed']
            existing, = [r['text'] for r in request.records if r.get('role')=='existing']
            assert {changed,existing} == {GREEN,BLUE}
            maintenance_calls.append(changed)
            return json.dumps(dict(question=None,text='Independent unrelated source thoughts.',
                                   relations=[],reuse_candidate=None))
        for thought,_ in thoughts:
            assert consolidate_exact(roles['maintenance'],SCHEMA,thought,maintenance_model) == 'completed'
            assert consolidate_exact(roles['maintenance'],SCHEMA,thought,maintenance_model) == 'not_claimed'
        assert sorted(maintenance_calls) == sorted((GREEN,BLUE))
        ids = [thought for thought,_ in thoughts]
        assert db.execute(f'SELECT status,completed_version,attempts FROM {SCHEMA}.memory_thought_work '
                          'WHERE thought_id=ANY(%s)',(ids,)).fetchall() == [('completed',1,1)]*2
        assert db.execute(f'SELECT count(*) FROM {SCHEMA}.memory_link_slots WHERE job_id=ANY(%s)',(ids,)).fetchone() == (0,)
        assert db.execute(f'SELECT count(*) FROM {SCHEMA}.memory_thought_versions').fetchone() == (2,)
        assert db.execute(f'SELECT count(*) FROM {SCHEMA}.memory_thought_links').fetchone() == (0,)
    return dict(stage='test',model_reply_source='scripted',source_jobs_completed=2,question_jobs_completed=1,
                maintenance_jobs_completed=2,query_attempts=len(query_calls),maintenance_attempts=len(maintenance_calls),
                cross_scope_denied=True,query_exact_replay=True,maintenance_exact_replay=True,paused_claims_refused=True,
                leases_released=True,extra_graph_publications=0,elapsed_seconds=round(monotonic()-started,3))


if __name__ == '__main__':
    from os import environ
    print(json.dumps(verify(environ),sort_keys=True))
