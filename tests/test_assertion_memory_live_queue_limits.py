import asyncio
from contextlib import closing, contextmanager
import sqlite3
from pathlib import Path
import threading
from tempfile import TemporaryDirectory
import unittest
from prototypes.assertion_memory.processing_pool import ProcessingPool
from prototypes.assertion_memory.query_jobs import QueryJobs
from prototypes.assertion_memory.queue_parallelism import INITIAL, set_limits

class LiveLimitTest(unittest.IsolatedAsyncioTestCase):
    async def test_downshift_drains_without_starting_extra_work(self):
        with TemporaryDirectory() as tmp:
            keys = [f'q{i}' for i in range(5)]
            releases = {q: threading.Event() for q in keys}
            def run(query):
                if not releases[query].wait(10):
                    raise RuntimeError('barrier timed out')
                return {'answer_accepted': True}
            jobs = QueryJobs(Path(tmp)/'queue.sqlite3', run, lambda **_: None,
                             workers=8, live_limits=True)
            def states():
                with closing(jobs._connect()) as db:
                    return dict(db.execute('SELECT request_key,state FROM memory_interactive_queries'))
            async def wait_for(predicate):
                for _ in range(160):
                    state = states()
                    if predicate(state):
                        return state
                    await asyncio.sleep(.025)
                self.fail(f'states: {states()}')
            async with jobs.lifespan():
                try:
                    for key in keys:
                        jobs._submission(jobs._wire({'query': key}), key, insert=True)
                    jobs.signal.set()
                    state = await wait_for(lambda x: list(x.values()).count('running') == 4)
                    active = [key for key in keys if state[key] == 'running']
                    queued = next(key for key in keys if state[key] == 'queued')
                    with closing(jobs._connect()) as db:
                        db.execute('BEGIN IMMEDIATE')
                        set_limits(db, limits={'questions':2,'utterances':2,'links':1},
                                   expected_revision=INITIAL)
                        db.commit()
                    for key in active[:2]:
                        releases[key].set()
                    await wait_for(lambda x: list(x.values()).count('completed') == 2)
                    await asyncio.sleep(.35)
                    self.assertEqual(states()[queued], 'queued')
                    releases[active[2]].set()
                    await wait_for(lambda x: x[queued] == 'running')
                finally:
                    for event in releases.values():
                        event.set()
                await wait_for(lambda x: list(x.values()).count('completed') == 5)


class BackgroundLimitTest(unittest.TestCase):
    def test_temporary_busy_limit_read_retries_before_claim(self):
        class Worker:
            model = None

            def run_once(self):
                return True

        @contextmanager
        def factory(lane, observer):
            yield Worker()

        reads = []

        def lane_limit(lane):
            reads.append(lane)
            if len(reads) == 1:
                error = sqlite3.OperationalError('database is locked')
                error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                raise error
            return 1

        result = ProcessingPool(factory, limit=1, poll_seconds=.01,
                                lane_limits=lane_limit).run()
        self.assertEqual(result['completed'], 1)
        self.assertGreaterEqual(len(reads), 2)
