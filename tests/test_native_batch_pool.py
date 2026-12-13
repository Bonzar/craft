"""Stock native scheduler: separate scopes overlap, related batches keep order."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch
import fcntl
import sqlite3

from prototypes.assertion_memory.capture_batch import authorized_machine_batch, capture
from prototypes.assertion_memory.mcp_server import ServiceConfig, run_worker
from prototypes.assertion_memory.processing_control import INITIAL as PAUSE_INITIAL, set_control
from prototypes.assertion_memory.queue_parallelism import INITIAL, set_limits
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_processing import TracedThoughtWorker


class NativeBatchPoolTest(TestCase):
    def test_limit_two_advances_an_independent_scope_before_releasing_first(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        config=ServiceConfig(str(folder/'fixture.sqlite'), 'subprocess', command=('unused',),
                             processing_session_ids=(), source_workers=1, worker_idle_seconds=.05)
        a1,b1,same_scope=[c*64 for c in 'abd']
        backlog=[f'{i:064x}' for i in range(1,98)]
        expected_order=[a1,*backlog,same_scope]
        with MemoryStore(config.db) as db:
            service=config.service(db)
            streams={k:service.ingest_register('fixture-'+k,k) for k in ('a','b','c')}
            events={}
            rows=[(batch,'a','first',seq) for seq,batch in enumerate([a1,*backlog],1)]
            rows += [(same_scope,'c','first',1),(b1,'b','second',1)]
            for batch,key,scope,seq in rows:
                delivery={f: streams[key][f] for f in ('stream_id','epoch')} | {'seq':seq}
                message=dict(session_id=key,scope=scope,message_id=f'm{seq}',actor_id=key,role='user',
                             text='Synthetic test',source=f'fixture://{key}/{seq}',delivery=delivery)
                with authorized_machine_batch():
                    events[batch]=capture(service,batch,[message])['receipts'][0]['event']['id']
            with db.transaction(write=True) as sql:
                set_limits(sql,limits={'questions':1,'utterances':2,'links':1},expected_revision=INITIAL)
        first_seen=Event()
        observed=[];order=[]
        def complete(worker,event_ids,limit,*,capture_batch_id):
            self.assertEqual(event_ids,[events[capture_batch_id]])
            if capture_batch_id in expected_order:order.append(capture_batch_id)
            if capture_batch_id==a1:
                first_seen.set()
                with closing(sqlite3.connect(config.db, timeout=1)) as observer:
                    from time import monotonic, sleep
                    deadline=monotonic()+3
                    while monotonic()<deadline:
                        states=dict(observer.execute('select batch_id,state from memory_capture_batches'))
                        if states[b1]=='completed':
                            observed.append(states)
                            break
                        sleep(.01)
            if capture_batch_id==b1:
                self.assertTrue(first_seen.wait(2))
            with worker.queue.store.transaction(write=True) as db:
                db.execute("UPDATE memory_capture_jobs SET status='completed',phase='done' WHERE event_id=?",event_ids)
        with patch.object(TracedThoughtWorker,'process_source_group',complete):
            run_worker(config)
        self.assertEqual(observed,[dict.fromkeys([*backlog,same_scope],'pending') | {a1:'dispatching',b1:'completed'}])
        self.assertEqual(order,expected_order)
        with MemoryStore(config.db) as db:
            self.assertEqual(dict(db._connection.execute('select batch_id,state from memory_capture_batches')),
                             dict.fromkeys(events,'completed'))
        with open(config.db+'.worker.lock','a') as guard:
            fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)

    def test_native_lane_observes_committed_pause_and_fresh_worker_resumes(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        config = ServiceConfig(str(folder / 'fixture.sqlite'), 'subprocess', command=('unused',),
                               processing_session_ids=(), source_workers=1, worker_idle_seconds=.02)
        first, second = 'a' * 64, 'b' * 64
        with MemoryStore(config.db) as store:
            service = config.service(store)
            stream = service.ingest_register('fixture-pause', 'a')
            for position, batch in enumerate((first, second), 1):
                delivery = {k: stream[k] for k in ('stream_id', 'epoch')} | {'seq': position}
                row = dict(session_id='a', scope='scope-a', message_id=f'm{position}', actor_id='fixture',
                           role='user', position=position, text='Synthetic fixture.',
                           source=f'fixture://a/{position}', delivery=delivery)
                with authorized_machine_batch():
                    capture(service, batch, [row])

        dispatched = []
        paused_revision = None

        def finish(worker, event_ids, limit, *, capture_batch_id):
            nonlocal paused_revision
            dispatched.append(capture_batch_id)
            with worker.queue.store.transaction(write=True) as sql:
                sql.execute("UPDATE memory_capture_jobs SET status='completed',phase='done' WHERE id=?",
                            event_ids)
                if capture_batch_id == first:
                    _, paused_revision = set_control(sql, paused=True, expected_revision=PAUSE_INITIAL)

        def states():
            with MemoryStore(config.db) as store, store.transaction() as sql:
                return dict(sql.execute('SELECT batch_id,state FROM memory_capture_batches'))

        with patch.object(TracedThoughtWorker, 'process_source_group', finish):
            run_worker(config)
            self.assertEqual(states(), {first: 'completed', second: 'pending'})
            self.assertEqual(dispatched, [first])
            self.assertIsNotNone(paused_revision)
            run_worker(config)
            self.assertEqual(dispatched, [first])
            with MemoryStore(config.db) as store, store.transaction(write=True) as sql:
                set_control(sql, paused=False, expected_revision=paused_revision)
            run_worker(config)

        self.assertEqual(dispatched, [first, second])
        self.assertEqual(states(), {first: 'completed', second: 'completed'})

    def test_exclusion_preserves_new_intake_and_fences_interrupted_provider_call(self):
        from prototypes.assertion_memory.queue_session_control import update
        path=Path(self.enterContext(TemporaryDirectory()))/'fixture.sqlite'
        config=ServiceConfig(str(path),'subprocess',command=('never-executed',),
                             worker_idle_seconds=.02,processing_session_ids=())
        cancelled,excluded,admitted=[c*64 for c in 'efa']
        with MemoryStore(config.db) as store:
            service=config.service(store)
            events={}
            for batch,session,seq in ((cancelled,'drop',1),(excluded,'drop',2),(admitted,'keep',1)):
                stream=service.ingest_register('fixture-'+session,session)
                delivery={k:stream[k] for k in ('stream_id','epoch')}|{'seq':seq}
                row=dict(session_id=session,scope=session,message_id=str(seq),actor_id='fixture',
                         role='user',position=seq,text='Fictional fixture.',
                         source='fixture://'+session+'/'+str(seq),delivery=delivery)
                with authorized_machine_batch():
                    events[batch]=capture(service,batch,[row])['receipts'][0]['event']['id']
            with store.transaction(write=True) as db:
                db.execute("UPDATE memory_capture_batches SET state='dispatching' WHERE batch_id=?",(cancelled,))
                revision=update(db,selected_session_ids=['keep'],expected_revision=INITIAL)['revision']

        seen=[]
        def complete(worker,event_ids,limit,*,capture_batch_id):
            seen.append(capture_batch_id)
            with worker.queue.store.transaction(write=True) as db:
                db.execute("UPDATE memory_capture_jobs SET status='completed',phase='done' WHERE id=?",event_ids)

        def states():
            with MemoryStore(config.db) as store, store.transaction() as db:
                return {k:(s,e) for k,s,e in db.execute('SELECT batch_id,state,error_code FROM memory_capture_batches')}

        with patch.object(TracedThoughtWorker,'process_source_group',complete):
            run_worker(config)
            self.assertEqual(seen,[admitted])
            self.assertEqual(states(),{cancelled:('blocked','provider_outcome_unknown'),
                                        excluded:('pending',None),admitted:('completed',None)})
            with MemoryStore(config.db) as store,store.transaction(write=True) as db:
                update(db,selected_session_ids=['drop','keep'],expected_revision=revision)
            run_worker(config)
        self.assertEqual(seen,[admitted,excluded])
        self.assertEqual(states()[cancelled],('blocked','provider_outcome_unknown'))
