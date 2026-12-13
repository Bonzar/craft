import fcntl
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from prototypes.assertion_memory.http_server import create_http_app
from prototypes.assertion_memory.mcp_server import ServiceConfig, WorkerLauncher
from prototypes.assertion_memory.storage import MemoryStore


class LostWakeTest(IsolatedAsyncioTestCase):
    async def test_periodic_wake_picks_up_intake_rejected_by_departing_owner(self):
        directory = self.enterContext(TemporaryDirectory())
        config = ServiceConfig(str(Path(directory) / 'fixture.sqlite3'), 'subprocess',
                               command=('never-executed',), processing_session_ids=('admitted',),
                               worker_idle_seconds=.01, source_workers=1)
        ticks = []
        picked = []
        eligible_fixture_ids = []

        @asynccontextmanager
        async def controlled_clock(tick):
            ticks.append(tick)
            yield

        def launch(*args, **kwargs):
            # Keep the real launch/lease gate, with a no-model child fixture.
            with open(config.db + '.worker.lock', 'a') as worker_lock:
                fcntl.flock(worker_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with MemoryStore(config.db) as store, store.transaction(write=True) as db:
                    event = db.execute(
                        "SELECT id FROM memory_capture_jobs WHERE event_id=? "
                        "AND status IN ('pending','waiting_model')", (eligible_fixture_ids[0],)
                    ).fetchone()
                    self.assertIsNotNone(event)
                    picked.append(event[0])
                    db.execute(
                        "UPDATE memory_capture_jobs SET status='completed',phase='done' WHERE id=?", event
                    )
            return SimpleNamespace(pid=1)

        async def neutral(*args,**kwargs):
            self.fail('no HTTP requests are needed for this lifecycle fixture')

        with (
            patch('prototypes.assertion_memory.fresh_processing.reconcile_processing', controlled_clock),
            patch('prototypes.assertion_memory.mcp_server.subprocess.Popen', side_effect=launch) as spawn,
        ):
            app=create_http_app(config,'x'*64,'fixture.example',
                neutral_factory=lambda *a:(frozenset({'/memory-mcp-test-tools','/memory-api-test'}),neutral))
            async with app.lifespan():
                self.assertEqual(len(ticks),1)
                with open(config.db+'.worker.lock','a') as exiting:
                    fcntl.flock(exiting,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    with MemoryStore(config.db) as db:
                        service=config.service(db)
                        old=service.queue.capture_event('excluded','m1','Unselected fixture.',source='fixture')
                        event=service.queue.capture_event('admitted','m1','Selected fixture.',source='fixture')
                    eligible_fixture_ids.append(event.id)
                    self.assertFalse(WorkerLauncher(config).start()['scheduled'])
                    ticks[0]()
                    self.assertEqual(spawn.call_count,0)
                ticks[0]()
                self.assertEqual(picked,[event.id])
                self.assertEqual(spawn.call_count,1)
                with MemoryStore(config.db) as db:
                    states=dict(db._connection.execute('SELECT id,status FROM memory_capture_jobs'))
                    self.assertEqual(states,{old.id:'waiting_model',event.id:'completed'})
