import asyncio
import threading
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from prototypes.assertion_memory.query_jobs import QueryJobs


class QuestionPoolTests(unittest.IsolatedAsyncioTestCase):
    async def test_four_simultaneous_jobs_and_no_duplicate_claims(self):
        with TemporaryDirectory() as tmp:
            started = []
            lock = threading.Lock()
            release = threading.Event()

            def run(query):
                with lock:
                    started.append(query)
                if not release.wait(8):
                    raise RuntimeError('test barrier timed out')
                return {'answer_accepted': True}

            def counts():
                with closing(jobs._connect()) as conn:
                    return dict(conn.execute(
                        'SELECT state, count(*) FROM memory_interactive_queries GROUP BY state'))

            async def until(expected):
                for _ in range(200):
                    if await asyncio.to_thread(counts) == expected:
                        return
                    await asyncio.sleep(0.025)
                self.fail(f'expected {expected}, got {counts()}')

            jobs = QueryJobs(Path(tmp) / 'questions.sqlite3', run, lambda **_: None, workers=4)
            async with jobs.lifespan():
                try:
                    for i in range(5):
                        jobs._submission(jobs._wire({'query': f'q{i}'}), f'job-{i}', insert=True)
                    jobs.signal.set()
                    await until({'queued': 1, 'running': 4})
                    self.assertEqual(len(jobs.threads), 4)
                finally:
                    release.set()
                await until({'completed': 5})
                self.assertCountEqual(started, [f'q{i}' for i in range(5)])


if __name__ == '__main__':
    unittest.main()
