"""Generation-bound change causes become actual whole-refresh material."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from prototypes.assertion_memory.processing_control import INITIAL, set_control
from prototypes.assertion_memory.queue import CaptureQueue
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_store import ThoughtStore
from prototypes.assertion_memory.thought_worker import ThoughtWorker
from prototypes.assertion_memory.thought_worker_queue import ThoughtWorkQueue


class MaintenanceClaimPreflightTest(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory())) / 'fixture.sqlite'
        self.store = self.enterContext(MemoryStore(path))
        self.other = self.enterContext(MemoryStore(path))
        self.work = ThoughtWorkQueue(CaptureQueue(self.store))
        self.other_work = ThoughtWorkQueue(CaptureQueue(self.other))
        self.thought = ThoughtStore(self.other).publish('Synthetic maintenance subject.')
        self.store._connection.execute('PRAGMA busy_timeout=0')
        self.statements = []
        self.store._connection.set_trace_callback(self.statements.append)

    def test_empty_does_not_seek_writer(self):
        with self.other.transaction(write=True):
            self.assertIsNone(self.work.claim())
        self.assertNotIn('BEGIN IMMEDIATE', self.statements)

    def test_unexpired_foreign_lease_does_not_seek_writer(self):
        self.other_work.enqueue([self.thought])
        task = self.other_work.claim()
        self.assertEqual(task['thought_id'], self.thought.id)
        with self.other.transaction(write=True):
            self.assertIsNone(self.work.claim(thought_id=self.thought.id))
        self.assertNotIn('BEGIN IMMEDIATE', self.statements)
        self.assertEqual(self.work.get(self.thought.id)['lease_token'], task['lease_token'])

    def test_due_work_uses_writer_and_next_poll_sees_new_work(self):
        self.assertIsNone(self.work.claim())
        self.other_work.enqueue([self.thought])
        with self.other.transaction(write=True):
            with self.assertRaises(sqlite3.OperationalError) as error:
                self.work.claim()
            self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        task = self.work.claim()
        self.assertIn('BEGIN IMMEDIATE', self.statements)
        self.assertEqual(task['thought_id'], self.thought.id)
        self.assertEqual(task['attempts'], 1)

    def test_preflight_rechecks_competing_claim_and_pause_under_writer(self):
        self.other_work.enqueue([self.thought])
        transaction = self.store.transaction
        lease = None

        @contextmanager
        def lose_race(*, write=False):
            nonlocal lease
            if write:
                lease = self.other_work.claim()
            with transaction(write=write) as db:
                yield db

        with patch.object(self.store, 'transaction', lose_race):
            self.assertIsNone(self.work.claim())
        self.assertEqual(self.work.get(self.thought.id)['lease_token'], lease['lease_token'])
        self.other_work.finish(lease, self.thought.version)
        self.other_work.enqueue_refresh(self.thought, ('another-cause', 1))
        pause_revision = None

        @contextmanager
        def pause_race(*, write=False):
            nonlocal pause_revision
            if write:
                with self.other.transaction(write=True) as db:
                    _, pause_revision = set_control(db, paused=True, expected_revision=INITIAL)
            with transaction(write=write) as db:
                yield db

        with patch.object(self.store, 'transaction', pause_race):
            self.assertIsNone(self.work.claim())
        self.assertIsNotNone(pause_revision)
        self.assertEqual(self.work.get(self.thought.id)['status'], 'pending')
        self.statements.clear()
        with self.other.transaction(write=True):
            self.assertIsNone(self.work.claim())
        self.assertNotIn('BEGIN IMMEDIATE', self.statements)
        with self.other.transaction(write=True) as db:
            set_control(db, paused=False, expected_revision=pause_revision)
        self.assertEqual(self.work.claim()['thought_id'], self.thought.id)

    def test_expired_exhausted_lease_still_finalizes(self):
        self.other_work.enqueue([self.thought])
        self.other_work.claim()
        with self.other.transaction(write=True) as db:
            db.execute('UPDATE memory_thought_work SET lease_until=?,attempts=? WHERE thought_id=?',
                       (self.work.queue._time(-1), self.work.queue._max_attempts, self.thought.id))
        self.assertIsNone(self.work.claim())
        row = self.work.get(self.thought.id)
        self.assertEqual(row['status'], 'failed')
        self.assertIsNone(row['lease_token'])


class ThoughtRefreshCausesTest(unittest.TestCase):
    def test_related_new_material_is_passed_only_to_its_claimed_generation(self):
        with MemoryStore(':memory:') as memory:
            thoughts,queue=ThoughtStore(memory),CaptureQueue(memory)
            a=thoughts.publish('Existing basis A.')
            b=thoughts.publish('New related fact B.')
            newer=thoughts.publish('Newer related fact D.')
            whole=thoughts.publish('Whole content C.',question='What is known?',bases=[{'thought_id':a.id,'version':1}])
            engine=SimpleNamespace(store=memory,thoughts=thoughts,model=lambda request:self.fail('no model expected'),
                gateway=None,question_texts=thoughts.questions,retrieve=lambda *args,**kwargs:[whole])
            worker=ThoughtWorker(queue,engine,lane='maintenance')
            self.assertNotIn(b.id,[basis.get('thought_id') for basis in whole.bases])
            worker.work.request(whole,'refresh',('relevance',b.id,b.version))
            worker.work.enqueue_refresh(whole,(whole.id,whole.version))
            worker.work.enqueue_refresh(whole,(newer.id,newer.version,'retired'))
            first=worker.work.claim()
            worker.work.request(whole,'refresh',('relevance',newer.id,newer.version))
            received=[]
            def refresh(engine,current,*,additional=()):
                received.append([row.id for row in additional])
                self.assertEqual(current.bases[0]['thought_id'],a.id)
                return current
            with patch('prototypes.assertion_memory.thought_worker.refresh_thought',side_effect=refresh):
                result=worker._consolidate(first)
                self.assertEqual(result['status'],'pending')
                self.assertEqual(received,[[b.id]])
                second=worker.work.claim()
                self.assertEqual(worker._consolidate(second)['status'],'completed')
            self.assertEqual(received,[[b.id],[newer.id]])
            self.assertEqual(thoughts.get(whole.id),whole)

    def test_legacy_causes_backfill_one_unknown_order_group_and_completed_causes_are_not_reread(self):
        with MemoryStore(':memory:') as memory:
            thoughts,queue=ThoughtStore(memory),CaptureQueue(memory)
            whole=thoughts.publish('A whole thought.',question='Question?')
            work=ThoughtWorkQueue(queue)
            work.enqueue_refresh(whole,('old-child',1))
            with memory.transaction(write=True) as c:
                c.execute('DROP TABLE memory_thought_work_causes')
                c.execute('CREATE TABLE memory_thought_work_causes(thought_id TEXT NOT NULL,cause TEXT NOT NULL,PRIMARY KEY(thought_id,cause))')
                c.executemany('INSERT INTO memory_thought_work_causes VALUES(?,?)',
                    [(whole.id,json.dumps(['basis',f'old-{index}',1])) for index in range(20)])
                c.execute('UPDATE memory_thought_work SET desired_generation=7,completed_generation=5 WHERE thought_id=?',(whole.id,))
            work=ThoughtWorkQueue(queue)
            first=work.claim()
            self.assertEqual(len(work.causes(first)),20)
            with memory.transaction() as c:
                self.assertEqual({row[0] for row in c.execute('SELECT generation FROM memory_thought_work_causes')},{7})
            work.finish(first,whole.version)
            work.enqueue_refresh(whole,('new-child',1))
            second=work.claim()
            self.assertEqual(work.causes(second),[['basis','new-child',1]])
            with memory.transaction() as c:
                plan=c.execute('EXPLAIN QUERY PLAN SELECT cause FROM memory_thought_work_causes WHERE thought_id=? AND generation>? AND generation<=?',
                    (whole.id,7,8)).fetchall()
                self.assertTrue(any('SEARCH' in row[3] and 'generation' in row[3] for row in plan))


if __name__=='__main__':unittest.main()
