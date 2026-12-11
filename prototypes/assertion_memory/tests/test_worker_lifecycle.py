"""The idle worker releases its flock before deciding its final queue state."""
import fcntl
import tempfile
import threading
from unittest.mock import patch
import unittest

from prototypes.assertion_memory.engine import MemoryEngine
from prototypes.assertion_memory.queue import CaptureQueue
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.worker import LinkWorker
from prototypes.assertion_memory import mcp_server


class WorkerLifecycleTest(unittest.TestCase):
    def test_capture_after_last_idle_check_is_owned_by_reacquired_worker(self):
        with tempfile.TemporaryDirectory() as directory, MemoryStore(directory+'/memory.sqlite3') as store:
            queue = CaptureQueue(store)
            model = lambda request:('{"source_coverage":{"status":"unresolved","reason":"This ownership fixture leaves source meaning unresolved.","omissions":[]}}'
            if request.task=='Review source material coverage' else '{"assertions":[]}')
            worker = LinkWorker(queue,MemoryEngine(store,model=model,verify_overviews=True),source_first=True)
            with open(directory+'/worker.lock','a') as owner, open(directory+'/worker.lock','a') as contender:
                fcntl.flock(owner,fcntl.LOCK_EX | fcntl.LOCK_NB)
                def after_unlock():
                    # A new launcher can acquire the lock after the old owner
                    # releases it. Simulate capture whose earlier launcher lost.
                    fcntl.flock(contender,fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(contender,fcntl.LOCK_UN)
                    queue.capture_event('fiction','late','Fictional context',source='fixture://late')
                    return worker.seconds_until_work(with_model=True)
                self.assertFalse(mcp_server._idle_handoff(owner,after_unlock))
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(contender,fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(worker.run_once().status,'completed')

    def test_durable_owner_pause_drains_held_epoch_and_releases_worker_lease(self):
        from contextlib import nullcontext
        from pathlib import Path
        from prototypes.assertion_memory import processing_control, database_clear, thought_processing
        from prototypes.assertion_memory.queue_owner_domain import owner_operations
        from prototypes.assertion_memory.thought_runtime import initialize_empty

        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory,'memory.sqlite3').resolve()
            with MemoryStore(db) as store:
                self.assertTrue(initialize_empty(store))
            config=mcp_server.ServiceConfig(db=str(db),provider='none',worker_idle_seconds=120)
            owner=owner_operations(database=db,release_lease=nullcontext,identity=lambda:('fixture','release'))
            admitted,release,closed=threading.Event(),threading.Event(),threading.Event()
            turns=[]; errors=[]
            def turn(worker):
                if worker.lane!='source':
                    return None
                with worker.queue.store.transaction() as conn:
                    if processing_control.paused(conn):
                        return None
                turns.append('started'); admitted.set()
                if not release.wait(4):
                    raise AssertionError('admitted work was not allowed to finish')
                turns.append('finished')
                return True
            def run():
                try:
                    mcp_server.run_worker(config,limit=2)
                except BaseException as exc:
                    errors.append(exc)
                finally:
                    closed.set()
            # Keep one source slot to show the second turn cannot be admitted.
            from dataclasses import replace
            config=replace(config,source_workers=1)
            with patch.object(thought_processing.TracedThoughtWorker,'run_once',turn):
                thread=threading.Thread(target=run,daemon=True)
                thread.start()
                try:
                    self.assertTrue(admitted.wait(4),errors)
                    paused=owner('pause_set',dict(paused=True,expected_revision=processing_control.INITIAL))
                    self.assertTrue(paused['paused'])
                    self.assertTrue(owner('pause_prepare',{})['paused'])
                    with self.assertRaises(processing_control.Conflict):
                        owner('clear_commit',dict(expected_revision=owner('clear_prepare',{})['revision']))
                    self.assertFalse(closed.is_set())
                    self.assertEqual(turns,['started'])
                    release.set()
                    self.assertTrue(closed.wait(2), 'canonical worker retained lease until its idle timeout')
                    self.assertFalse(errors)
                    self.assertEqual(turns,['started','finished'])
                    with database_clear.database_lease(db,exclusive=True,worker=True):
                        pass
                    self.assertTrue(owner('clear_commit',dict(expected_revision=owner('clear_prepare',{})['revision']))['cleared'])
                    self.assertTrue(owner('pause_prepare',{})['paused'])
                    self.assertFalse(owner('pause_set',dict(paused=False,expected_revision=paused['revision']))['paused'])
                finally:
                    release.set()
                    thread.join(3)

    def test_empty_idle_queue_releases_worker_ownership(self):
        with tempfile.TemporaryFile() as owner:
            fcntl.flock(owner,fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(mcp_server._idle_handoff(owner,lambda:None))


if __name__ == '__main__':
    unittest.main()
