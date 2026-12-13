"""Run the scoped SQL publication contract on an isolated synthetic PG74."""
from hashlib import sha256
import json
from pathlib import Path
import sys

from pg74_inner_update_receipt_regression import SCHEMA, SESSION, SCOPE, run
from prototypes.assertion_memory.pg_current_update_worker import _VersionSink
from prototypes.assertion_memory.thought_payload import decode_payload
from prototypes.assertion_memory.thought_store import Thought

ROLE='pg74_scoped_worker_fixture_test'
PROFILE=sha256(b'pg74-isolated-test-profile-fixture').hexdigest()
ENTRY='qa_publish_scoped_update(text,text,text,text,text,text,text,text,jsonb)'


def exercise(connect,observer,claim_worker,arguments,claims):
    assert observer.execute("""SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolinherit,
                       rolreplication,rolbypassrls FROM pg_roles WHERE rolname=%s""",(ROLE,)).fetchone()==(
                           True,False,False,False,False,False,False)
    assert observer.execute("""SELECT p.oid::regprocedure::text FROM pg_proc p
       JOIN pg_namespace n ON n.oid=p.pronamespace
       WHERE n.nspname=%s AND has_function_privilege(%s,p.oid,'EXECUTE')""",(SCHEMA,ROLE)).fetchall()==[
        (f'{SCHEMA}.qa_publish_scoped_update(text,text,text,text,text,text,text,text,jsonb)',)]
    assert observer.execute("""SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
       WHERE n.nspname=%s AND c.relkind IN ('r','p','v','m','f') AND
       (has_table_privilege(%s,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
       OR has_any_column_privilege(%s,c.oid,'SELECT,INSERT,UPDATE,REFERENCES'))""",(SCHEMA,ROLE,ROLE)).fetchone()==(0,)
    assert claim_worker.execute("SELECT has_function_privilege(%s,'EXECUTE')",
        (SCHEMA+'.'+ENTRY,)).fetchone()==(False,)
    for batch,session,scope,receipt,head,*_ in arguments:
        observer.execute(f"""INSERT INTO {SCHEMA}.qa_scoped_update_admissions VALUES
            (%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+interval '5 minutes')""",
            (batch,ROLE,PROFILE,session,scope,head,receipt))
    head=arguments[0][4]

    def plan(index, raw, wire):
        prior=Thought(**decode_payload(wire))
        text=raw['prompt']
        card,proofs=_VersionSink(raw,prior).publish(text=text,question=None,origin=prior.origin,
              bases=[dict(event_id=raw['id'],span=dict(start=0,end=len(text)),meaning=text),
                     dict(thought_id=prior.id,version=prior.version)],
              metadata=dict(protocol='unified-thought-v1',verification='accepted'),
              thought_id=prior.id,expected_version=prior.version)
        batch,_,_,receipt,*_=arguments[index]
        return (PROFILE,batch,SESSION,SCOPE,receipt,claims[index][2],wire,card,proofs)

    def publish(params, *, rollback=False):
        with connect(ROLE) as worker, worker.transaction(force_rollback=rollback):
            assert worker.execute('SELECT current_user,session_user').fetchone()==(ROLE,ROLE)
            return worker.execute(f"""SELECT {SCHEMA}.qa_publish_scoped_update
               (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",params).fetchone()[0]

    def state():
        return observer.execute(f"""SELECT
          (SELECT current_version FROM {SCHEMA}.memory_thoughts WHERE id=%s),
          (SELECT count(*) FROM {SCHEMA}.qa_inner_update_receipts),
          (SELECT count(*) FROM {SCHEMA}.memory_current_capture_updates),
          (SELECT count(*) FROM {SCHEMA}.memory_capture_slots WHERE batch_id=ANY(%s))""",
          (head,[args[0] for args in arguments])).fetchone()

    def change(args,index,value):
        return args[:index]+(value,)+args[index+1:]

    a=plan(0,*claims[0][:2])
    stale_b=plan(1,*claims[1][:2])
    before=state()
    assert before==(1,0,0,2),before
    assert publish(change(a,0,'0'*64))=='deny_profile'
    assert publish(change(a,2,'foreign-session'))=='deny_profile'
    assert publish(change(a,3,'foreign-scope'))=='deny_profile'
    assert publish(change(a,4,'0'*64))=='deny_receipt'
    assert publish(change(a,5,'0'*32))=='reacquire_lease'
    assert state()==before
    invalid=json.loads(a[7])
    invalid['metadata']['unreviewed']='injected'
    assert publish(change(a,7,json.dumps(invalid)))=='deny_publication'
    assert state()==before
    assert publish(a,rollback=True)=='committed'
    assert state()==before
    assert publish(a)=='committed'
    assert state()==(2,1,1,1)
    assert publish(stale_b)=='refreeze_head'
    assert state()==(2,1,1,1)
    new_raw,new_prior=claim_worker.execute(f'SELECT * FROM {SCHEMA}.refresh_current_update(%s,%s,%s,%s)',
                                           (stale_b[1],head,stale_b[5],stale_b[6])).fetchone()
    assert new_raw==claims[1][0] and json.loads(new_prior)['version']==2
    b=plan(1,new_raw,new_prior)
    assert publish(b)=='committed'
    assert publish(a)==publish(b)=='already_committed'
    assert publish(change(b,5,'0'*32))=='deny_completion_conflict'
    assert state()==(3,2,2,0)
    rows=observer.execute(f"""SELECT u.event_id,u.prior_version,u.version,v.payload::jsonb,j.status,
                            j.lease_token,j.lease_until
       FROM {SCHEMA}.memory_current_capture_updates u
       JOIN {SCHEMA}.memory_thought_versions v USING(thought_id,version)
       JOIN {SCHEMA}.memory_capture_jobs j ON j.event_id=u.event_id
       WHERE u.thought_id=%s ORDER BY u.version""",(head,)).fetchall()
    assert len(rows)==2
    for index,(event,prior,version,card,status,lease,until) in enumerate(rows):
        raw=claims[index][0]
        assert (event,prior,version,status,lease,until)==(raw['id'],index+1,index+2,'completed',None,None)
        quote,prev=card['bases']
        assert (quote['event_id'],quote['meaning'],quote['span'])==(
            raw['id'],raw['prompt'],{'start':0,'end':len(raw['prompt'])})
        assert (prev['thought_id'],prev['version'])==(head,prior)
    print(json.dumps(dict(profile='synthetic_only',worker_role=ROLE,thought=head,versions=[
        dict(event=e,prior=p,version=v,bases=card['bases'],state=s) for e,p,v,card,s,_,_ in rows],
        current_head=3,attempt_receipts=2,completion_rows=2,retained_slots=0,duplicate_versions=0,
        stale_head_refrozen=True,invalid_material_rollback=True,injected_precommit_rollback=True,
        negative_writes=0,model_turns=0)))


if __name__=='__main__':
    run(Path(sys.argv[1]),exercise=exercise)
