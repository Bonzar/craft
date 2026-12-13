"""Exercise actual intake, scoped held claim, scheduler and atomic publication."""
import asyncio
from hashlib import sha256
import json
import os
from threading import Event
from time import monotonic, sleep

import test_pg74_scoped_update_contract as contract
from prototypes.assertion_memory.pg_current_update_worker import _VersionSink
from prototypes.assertion_memory.pg_scoped_update_review_worker import ScopedUpdateReviewWorker
from prototypes.assertion_memory.pg_source_scheduler_review import SourceScheduler
from prototypes.assertion_memory.thought_payload import decode_payload
from prototypes.assertion_memory.thought_store import Thought


class ScopedSchedulerFixture(contract.ScopedUpdateContract):
    migration = int(os.environ.get('ASSERTION_PACKAGED_PG_LEDGER', '75')) if os.environ.get('ASSERTION_PACKAGED_SCOPED_UPDATE')=='1' else 74

    def exercise_scope(self, connect, schema, scope, thought, inputs, corrections, admit):
        role='pg74_scoped_worker_fixture_test'
        if self.migration>=75:
            admissions='memory_scoped_update_admissions'
            receipt_source='scoped_update_source_receipt'
            attempts_table='memory_scoped_update_attempts'
        else:
            admissions='qa_scoped_update_admissions'
            receipt_source='qa_update_source_receipt'
            attempts_table='qa_inner_update_receipts'
        b_seen=Event()
        b_review_versions=[]

        def head():
            with connect() as observer:
                return observer.execute(f'SELECT current_version FROM {schema}.memory_thoughts WHERE id=%s',
                                        (thought,)).fetchone()[0]

        def worker(profile,text,checker,scope=scope):
            def model(request):
                if request.task=='Construct thought':
                    return json.dumps(dict(thoughts=[dict(text=text,question=None,support_fragments=[0])],
                                           needs_detail=None))
                self.assertEqual(request.task,'Verify thought')
                return json.dumps(dict(verdict='accept',text='Exact synthetic correction.'))
            return ScopedUpdateReviewWorker(schema,lambda:connect('pg72_capture_test'),lambda:connect(role),
                       *scope,profile,model,
                       lambda catalog,draft:dict(action='update',candidate=1,causes=[0]),checker)

        def checker_a(packet):
            self.assertTrue(b_seen.wait(6),'B did not review the same v1 snapshot')
            self.assertEqual(packet['candidate']['text'],'The kettle is green.')
            return {'verdict':{'decision':'yes'}}

        def checker_b(packet):
            b_review_versions.append(packet['candidate']['text'])
            if len(b_review_versions)==1:
                b_seen.set()
                deadline=monotonic()+6
                while monotonic()<deadline and head()!=2:
                    sleep(.015)
                self.assertEqual(head(),2)
            return {'verdict':{'decision':'yes'}}

        profiles=[sha256(f'pg74-update-scheduler-{index}'.encode()).hexdigest() for index in range(2)]
        workers=[worker(profile,text,checker) for profile,text,checker in zip(
            profiles,corrections,(checker_a,checker_b),strict=True)]
        receipts=[]
        with connect() as observer, connect(role) as scoped:
            execute=scoped.execute("""SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                     WHERE n.nspname=%s AND has_function_privilege(p.oid,'EXECUTE')""",(schema,)).fetchall()
            self.assertEqual(execute,[('dispatch_scoped_update',)])
            for profile,(batch,event) in zip(profiles,inputs,strict=True):
                source,_,digest=observer.execute(f'SELECT * FROM {schema}.{receipt_source}(%s,%s,%s)',
                                    (batch,*scope)).fetchone()
                self.assertEqual(event,source)
                receipts.append(digest)
                observer.execute(f"""INSERT INTO {schema}.{admissions} VALUES
                    (%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+interval '5 minutes')""",
                    (batch,role,profile,*scope,thought,digest))
            a,b=workers
            batch,source=inputs[0]
            receipt=receipts[0]
            foreign=worker(profiles[0],corrections[0],checker_a,(scope[0],'foreign-scope'))
            self.assertIsNone(foreign._dispatch('next'))
            self.assertIsNone(foreign._dispatch('claim',batch,receipt))
            self.assertIsNone(a._dispatch('claim',batch,'0'*64))
            old=a._dispatch('claim',batch,receipt)
            self.assertEqual(old['event']['id'],source)
            with observer.transaction():
                observer.execute(f"""UPDATE {schema}.memory_capture_jobs SET lease_until='2000-01-01T00:00:00+00:00'
                                      WHERE event_id=%s""",(source,))
            prior=Thought(**decode_payload(old['prior']))
            text=old['event']['prompt']
            card,proofs=_VersionSink(old['event'],prior).publish(text=text,question=None,origin=prior.origin,
                bases=[dict(event_id=source,span=dict(start=0,end=len(text)),meaning=text),
                       dict(thought_id=thought,version=1)],metadata=dict(protocol='unified-thought-v1',verification='accepted'),
                thought_id=thought,expected_version=1)
            self.assertEqual(a._dispatch('publish',batch,receipt,old['token'],old['prior'],card,proofs),
                             'reacquire_lease')
            self.assertEqual(head(),1)

        async def schedule():
            scheduler=SourceScheduler(workers)
            async with scheduler.lifespan() as task:
                async with asyncio.timeout(12):
                    while scheduler.completed!=2:
                        if task.done():
                            task.result()
                        await asyncio.sleep(.025)
            self.assertEqual(scheduler.completed,2)
        asyncio.run(schedule())
        self.assertEqual(b_review_versions,['The kettle is green.','The kettle is red.'])
        with connect() as observer:
            rows=observer.execute(f"""SELECT u.event_id,u.prior_version,u.version,v.payload::jsonb,j.status,
                                     j.attempts,j.lease_token
                FROM {schema}.memory_current_capture_updates u
                JOIN {schema}.memory_thought_versions v USING(thought_id,version)
                JOIN {schema}.memory_capture_jobs j ON j.event_id=u.event_id
                WHERE u.thought_id=%s ORDER BY u.version""",(thought,)).fetchall()
            self.assertEqual(len(rows),2)
            for i,((event,prior,version,card,status,attempts,lease),(_,expected),text) in enumerate(
                    zip(rows,inputs,corrections,strict=True)):
                self.assertEqual((event,prior,version,status,attempts,lease),
                                 (expected,i+1,i+2,'completed',2-i,None))
                quote,predecessor=card['bases']
                self.assertEqual((quote['event_id'],quote['meaning'],quote['span']),
                                 (event,text,dict(start=0,end=len(text))))
                self.assertEqual((predecessor['thought_id'],predecessor['version']),(thought,prior))
            self.assertEqual(observer.execute(f'SELECT count(*) FROM {schema}.{attempts_table}').fetchone(),(2,))
            self.assertEqual(observer.execute(f'SELECT count(*) FROM {schema}.memory_capture_slots WHERE batch_id IS NOT NULL').fetchone(),(0,))
        for index,((key,event),text) in enumerate(zip(inputs,corrections,strict=True),3):
            replay=asyncio.run(admit(key,[(index,'source fixture','user',text)],held=True,expected_ack=[4]))
            self.assertEqual(replay,[event])
        self.assertFalse(a.step(lambda:False) or b.step(lambda:False))
        with connect() as observer:
            self.assertEqual(observer.execute(f'SELECT count(*) FROM {schema}.{attempts_table}').fetchone(),(2,))
            self.assertEqual(observer.execute(f'SELECT count(*) FROM {schema}.memory_current_capture_updates').fetchone(),(2,))
            self.assertEqual(observer.execute(f'SELECT count(*) FROM {schema}.memory_capture_slots WHERE batch_id IS NOT NULL').fetchone(),(0,))
        self.assertEqual(head(),3)
        print(json.dumps(dict(thought=thought,versions=[
            dict(event=row[0],prior=row[1],version=row[2],bases=row[3]['bases'],state=row[4],attempts=row[5])
            for row in rows],old_lease_denied=True,foreign_scope_denied=True,head_refrozen=True,
            intake_replay_same_ids=True,scheduler_replay_idle=True,retained_slots=0,model_calls=0)))


if __name__=='__main__':
    contract.unittest.main()
