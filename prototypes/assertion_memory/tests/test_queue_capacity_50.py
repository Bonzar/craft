"""Durable defaults and actual live lane admission without a provider."""
import asyncio
from contextlib import closing, contextmanager
import sqlite3
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase

from ..mcp_server import ServiceConfig
from ..processing_pool import ProcessingPool
from ..query_jobs import QueryJobs
from ..queue_parallelism import DEFAULTS, INITIAL, MAXIMUMS, processing_capacity, read_limits, set_limits
from ..processing_control import Conflict


def put(path, **limits):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        state = read_limits(db)
        return set_limits(db, limits={k: limits.get(k, state[k]) for k in DEFAULTS},
                          expected_revision=state['revision'])


class QueueCapacity(TestCase):
    def test_native_defaults_backpressure_and_live_edits(self):
        with TemporaryDirectory() as scratch:
            path = str(Path(scratch) / 'slots.sqlite')
            config = ServiceConfig(db=path, provider='none')
            jobs = QueryJobs(path, None, None)
            jobs._init()
            self.assertEqual((config.source_workers, jobs.workers), (50, 50))
            self.assertIsNone(MAXIMUMS)
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(read_limits(db), {**dict.fromkeys(DEFAULTS, 50), 'revision': INITIAL})
                db.executemany(
                    "INSERT INTO memory_interactive_queries(id,arguments,state,created) VALUES(?,'{}','queued',?)",
                    [(str(i), i) for i in range(52)])
            pool = ProcessingPool(None, **processing_capacity(config))
            self.assertEqual(pool._lane_names, {})
            self.assertTrue(all(jobs._claim() for _ in range(50)))
            self.assertIsNone(jobs._claim())
            put(path, questions=51, utterances=72, links=93)
            self.assertEqual((pool._ceiling('source'), pool._ceiling('maintenance')), (72, 93))
            self.assertTrue(jobs._claim())
            put(path, questions=1)
            self.assertIsNone(jobs._claim())
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(dict(db.execute("SELECT state,count(*) FROM memory_interactive_queries GROUP BY state")),
                                 {'running': 51, 'queued': 1})

    def test_legacy_override_is_read_without_touching_legacy_storage(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute("""CREATE TABLE memory_queue_parallelism (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                questions INTEGER NOT NULL CHECK(questions BETWEEN 1 AND 8),
                utterances INTEGER NOT NULL CHECK(utterances BETWEEN 1 AND 4),
                links INTEGER NOT NULL CHECK(links BETWEEN 1 AND 4), revision TEXT NOT NULL)""")
            old_revision = 'a'*32
            db.execute('INSERT INTO memory_queue_parallelism VALUES(1,8,4,4,?)', (old_revision,))
            db.commit()
            self.assertEqual(read_limits(db), dict(questions=8,utterances=4,links=4,revision=old_revision))
            db.execute('BEGIN IMMEDIATE')
            with self.assertRaises(Conflict):
                set_limits(db, limits=DEFAULTS, expected_revision='b'*32)
            limits = dict(questions=61,utterances=103,links=117)
            upgraded = set_limits(db, limits=limits, expected_revision=old_revision)
            self.assertNotEqual(upgraded['revision'], old_revision)
            db.rollback()
            self.assertEqual(db.execute('SELECT questions FROM memory_queue_parallelism').fetchone(), (8,))
            db.execute('BEGIN IMMEDIATE')
            upgraded = set_limits(db, limits=limits, expected_revision=old_revision)
            db.commit()
            self.assertEqual(read_limits(db), {**limits,'revision':upgraded['revision']})
            self.assertEqual(db.execute('SELECT questions,utterances,links,revision FROM memory_queue_parallelism').fetchone(),
                             (8,4,4,old_revision))
            db.execute('BEGIN IMMEDIATE')
            with self.assertRaises(Conflict):
                set_limits(db,limits=DEFAULTS,expected_revision=old_revision)
            db.rollback()

    def test_processing_pool_grows_and_shrinks_without_interruption(self):
        with TemporaryDirectory() as scratch:
            path = str(Path(scratch) / 'slots.sqlite')
            config = ServiceConfig(db=path, provider='none')
            put(path, questions=50,utterances=1,links=2)
            active, finished = {'source':0,'maintenance':0}, {'source':0,'maintenance':0}
            release = {lane: threading.Semaphore(0) for lane in active}
            stop = threading.Event()
            tick = threading.Condition()

            @contextmanager
            def factory(lane, observe):
                class Worker:
                    model = None
                    def run_once(self):
                        with tick:
                            active[lane] += 1
                            tick.notify_all()
                        if not release[lane].acquire(timeout=8):
                            raise AssertionError('processing worker was not released')
                        with tick:
                            active[lane] -= 1
                            finished[lane] += 1
                            tick.notify_all()
                        return object()
                yield Worker()

            def until(predicate):
                with tick:self.assertTrue(tick.wait_for(predicate, timeout=4), (active, finished))

            pool = ProcessingPool(factory, is_pausing=stop.is_set, poll_seconds=.01, **processing_capacity(config))
            errors = []
            def run():
                try:pool.run()
                except Exception as error:errors.append(error)
            supervisor = threading.Thread(target=run)
            supervisor.start()
            try:
                until(lambda:active=={'source':1,'maintenance':2})
                put(path,utterances=3,links=1)
                until(lambda:active=={'source':3,'maintenance':2})
                release['maintenance'].release()
                until(lambda:finished['maintenance']==1)
                time.sleep(.07)
                self.assertEqual(active['maintenance'],1)
                release['maintenance'].release()
                until(lambda:finished['maintenance']==2 and active['maintenance']==1)
                self.assertEqual(active['source'],3)
            finally:
                stop.set()
                for lane in active:release[lane].release(6)
                supervisor.join(5)
            self.assertFalse(supervisor.is_alive())
            self.assertEqual(errors,[])


class QueueRealTime(IsolatedAsyncioTestCase):
    async def test_question_worker_dispatches_lazy_and_rechecks_limit_inside_claim(self):
        with TemporaryDirectory() as scratch:
            path = str(Path(scratch) / 'slots.sqlite')
            permits = threading.Semaphore(0)
            lock = threading.Lock()
            started = []
            def run(question):
                with lock:started.append(question)
                if not permits.acquire(timeout=7):
                    raise AssertionError('question worker was not released')
                return {'answer_accepted':True}
            async def until(count):
                async with asyncio.timeout(5):
                    while len(started)<count:
                        await asyncio.sleep(.02)
            jobs = QueryJobs(path, run, None)
            put(path, questions=1)
            async with jobs.lifespan():
                try:
                    with closing(sqlite3.connect(path)) as db, db:
                        db.executemany(
                            "INSERT INTO memory_interactive_queries(id,arguments,state,created) VALUES(?,?,'queued',?)",
                            [(str(i), f'{{"question":"{i}"}}', i) for i in range(4)])
                    jobs.signal.set()
                    await until(1)
                    put(path,questions=1_000_000)
                    await until(4)
                    self.assertEqual(len(jobs.threads),4)
                    put(path,questions=1)
                    with closing(sqlite3.connect(path)) as db, db:
                        db.execute("INSERT INTO memory_interactive_queries(id,arguments,state,created) VALUES('next','{\"question\":\"next\"}','queued',4)")
                    permits.release(3)
                    await asyncio.sleep(.25)
                    self.assertEqual(len(started),4)
                    permits.release()
                    await until(5)
                finally:permits.release(6)
