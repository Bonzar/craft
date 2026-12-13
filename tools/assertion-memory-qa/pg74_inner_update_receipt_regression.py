"""Prove internal UPDATE attempt receipt atomicity on disposable PG74 only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from hashlib import sha256
import json
from pathlib import Path
import sys
from threading import Barrier

import psycopg

from prototypes.assertion_memory.capture_batch import validated_batch_material
from prototypes.assertion_memory.pg_current_group_worker import run_group
from prototypes.assertion_memory.queue import _identity
from prototypes.assertion_memory.service import _payload_fingerprint

SCHEMA='pg72_data_test'
DATABASE='assertion_pg73_sol_fixture'
SESSION,SCOPE,STREAM,EPOCH=(f'pg74-inner-{k}' for k in ('session','scope','stream','epoch'))
PRODUCER=sha256(b'pg74-inner-receipt-synthetic').hexdigest()


def run(socket, *, exercise=None):
    if not socket.is_absolute() or not (socket/'.s.PGSQL.5432').is_socket():
        raise ValueError('expected isolated Unix socket')

    def connect(role='postgres'):
        return psycopg.connect(host=str(socket),port=5432,dbname=DATABASE,user=role,
                               autocommit=True,connect_timeout=3,options='-c statement_timeout=8000')

    def send(issuer, key, messages):
        batch=sha256(key.encode()).hexdigest()
        rows=[dict(session_id=SESSION,scope=SCOPE,message_id=f'pg74-inner-{i}',actor_id=actor,role='user',
                   source='capture://pg74-inner-fixture',text=text,
                   delivery=dict(stream_id=STREAM,epoch=EPOCH,seq=i)) for i,actor,text in messages]
        *_, seq, members, request=validated_batch_material(batch,rows)
        packed=[]
        for row in rows:
            ident=_identity('event',SESSION,row['message_id'],row['text'],row['actor_id'],row['message_id'])
            fields=[row[k] for k in ('session_id','message_id','actor_id','text','source','scope','role')]+[None]
            fingerprint=_payload_fingerprint(json.dumps(fields,ensure_ascii=False))
            source={key:value for key,value in row.items() if key!='delivery'}
            packed.append(dict(event_id=ident,fingerprint=fingerprint,message=source))
        seed=(PRODUCER,batch,STREAM,EPOCH,seq)
        if len(packed)==1:
            item,=packed
            result=issuer.execute(f"""SELECT {SCHEMA}.admit_private_capture(%s,%s,%s,%s,%s::bigint,%s,%s,%s,%s,%s)""",
                seed+(item['event_id'],members,request,json.dumps(item['message']),item['fingerprint'])).fetchone()[0]
        else:
            result=issuer.execute(f"""SELECT {SCHEMA}.admit_private_capture_envelope(%s,%s,%s,%s,%s::bigint,%s,%s,%s::jsonb)""",
                seed+(members,request,json.dumps(packed))).fetchone()[0]
        assert result['acked_through']==seq+len(rows)-1
        return batch

    class SeedCycle:
        def construct(self,envelope):
            return {'thoughts':[
                dict(text='The kettle is green.',question=None,support_fragments=[0]),
                dict(text='The stool is blue.',question=None,support_fragments=[1])], 'needs_detail':None}
        def verify(self,*args,**kwargs):
            return ()
        def source_coverage(self,*args):
            return []

    capture=lambda:connect('pg72_capture_test')
    signature='qa_record_inner_update(text,text,text,text,text,int,text,text,int,int,text,text)'
    with connect() as observer, connect('pg72_capture_issuer_test') as issuer, capture() as worker:
        assert observer.execute(f"""SELECT current_database(),inet_server_addr() IS NULL,
          (SELECT max(version) FROM {SCHEMA}.memory_base_pg_migrations),
          (SELECT count(*) FROM {SCHEMA}.memory_raw_events)""").fetchone()==(DATABASE,True,74,0)
        assert worker.execute("SELECT has_function_privilege(%s,'EXECUTE')",
                              (SCHEMA+'.'+signature,)).fetchone()==(False,)
        with observer.transaction():
            observer.execute(f'''INSERT INTO {SCHEMA}.memory_ingest_streams(stream_id,producer_id,session_id,epoch)
                                 VALUES(%s,'pg74-inner-fixture',%s,%s)''',(STREAM,SESSION,EPOCH))
            observer.execute(f'''INSERT INTO {SCHEMA}.memory_ingest_principal_grants VALUES
                                 ('test',%s,'pg74-inner-fixture',%s,%s,%s,true)''',(PRODUCER,SESSION,STREAM,EPOCH))
            observer.execute(f'INSERT INTO {SCHEMA}.memory_review_single_lane VALUES(%s,%s,%s)',(PRODUCER,SESSION,SCOPE))
        original=send(issuer,'base',[(1,'first','The kettle is green.'),(2,'second','The stool is blue.')])
        assert run_group(capture,SCHEMA,original,lambda:nullcontext(SeedCycle()),(
            lambda catalog,draft:{'action':'new','candidate':None,'causes':[0]},
            lambda packet:{'verdict':{'decision':'yes'}}))=='committed'
        head,=observer.execute(f"""SELECT p.thought_id FROM {SCHEMA}.memory_private_capture_thoughts p
          JOIN {SCHEMA}.memory_raw_events e ON e.id=p.event_id WHERE e.session_id=%s AND e.actor='first'""",
          (SESSION,)).fetchone()
        arguments=[]
        expected_sources=[]
        claims=[]
        for seq,text in ((3,'The kettle is red.'),(4,'The kettle is blue.')):
            batch=send(issuer,str(seq),[(seq,'first',text)])
            raw,head_body,lease=worker.execute(f'SELECT * FROM {SCHEMA}.claim_current_update(%s,%s)',(batch,head)).fetchone()
            event,body,receipt=observer.execute(f'SELECT * FROM {SCHEMA}.qa_update_source_receipt(%s,%s,%s)',
                                             (batch,SESSION,SCOPE)).fetchone()
            assert (raw['id'],raw['prompt'],body)==(event,text,text)
            assert json.loads(head_body)['version']==1
            arguments.append((batch,SESSION,SCOPE,receipt,head,1,sha256(head_body.encode()).hexdigest(),
                              lease,0,len(text),text,sha256(f'fixture-review-{seq}'.encode()).hexdigest()))
            expected_sources.append((event,text))
            claims.append((raw,head_body,lease))
        if exercise is not None:
            return exercise(connect,observer,worker,arguments,claims)
        command=f'SELECT {SCHEMA}.qa_record_inner_update(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)'
        def record(params, *, rollback=False):
            with connect() as db, db.transaction(force_rollback=rollback):
                db.execute('SET LOCAL ROLE pg72_setup_test')
                return db.execute(command,params).fetchone()[0]
        def count():
            return observer.execute(f'SELECT count(*) FROM {SCHEMA}.qa_inner_update_receipts').fetchone()[0]
        def change(args,index,value):
            return args[:index]+(value,)+args[index+1:]
        first,second=arguments
        failures=[record(change(first,2,'foreign-scope')),record(change(first,1,'foreign-session')),
                  record(change(first,3,'0'*64)),record(change(first,7,'0'*32)),
                  record(change(first,5,2)),record(change(first,10,'different quote'))]
        assert failures==['deny_receipt','deny_receipt','deny_receipt','reacquire_lease','refreeze_head','deny_material']
        assert count()==0
        assert record(first,rollback=True)=='recorded' and count()==0
        barrier=Barrier(2)
        def attempt():
            barrier.wait(timeout=4)
            return record(first)
        with ThreadPoolExecutor(2) as pool:
            results=[pool.submit(attempt) for _ in range(2)]
            assert sorted(item.result(timeout=8) for item in results)==['already_recorded','recorded']
        assert record(change(first,11,'8'*64))=='deny_conflict'
        assert record(second)=='recorded'
        assert record(second)=='already_recorded'
        observer.execute(f"""UPDATE {SCHEMA}.memory_capture_jobs SET lease_until='2000-01-01T00:00:00+00:00'
                              WHERE event_id=%s""",(expected_sources[1][0],))
        assert record(second)=='reacquire_lease'
        receipts=observer.execute(f"""SELECT event_id,binding->>'quote',binding->>'head',binding->>'version'
                            FROM {SCHEMA}.qa_inner_update_receipts ORDER BY event_id""").fetchall()
        assert sorted(receipts)==sorted((event,text,head,'1') for event,text in expected_sources)
        versions=observer.execute(f'SELECT version FROM {SCHEMA}.memory_thought_versions WHERE thought_id=%s',
                                  (head,)).fetchall()
        assert versions==[(1,)]
        assert observer.execute(f'SELECT count(*) FROM {SCHEMA}.memory_current_capture_updates').fetchone()==(0,)
        print(json.dumps(dict(internal_receipts=receipts,head_versions=versions,denials=failures,
                              expired='reacquire_lease',rollback_verified=True,concurrent_duplicates=0,
                              runtime_update=False,model_turns=0)))


if __name__=='__main__':
    run(Path(sys.argv[1]))
