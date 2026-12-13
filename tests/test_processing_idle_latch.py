"""Deterministic regressions for idle observations between supervisor samples."""
import time
import unittest

from prototypes.assertion_memory.processing_pool import ProcessingPool


class ProcessingIdleLatchTest(unittest.TestCase):
    def fixture(self):
        pool=ProcessingPool(None,source_workers=2,maintenance_workers=2,idle_seconds=.01)
        pool._lane_names={0:'source',1:'maintenance'}
        pool._idle={0:False,1:False}
        pool._reserved=2
        pool._lane_reserved={'source':1,'maintenance':1}
        pool._last_work=time.monotonic()-1
        return pool

    def test_last_idle_completion_latches_before_supervisor_samples(self):
        pool=self.fixture()
        pool._finish(0,False,None)
        self.assertFalse(pool._stop)
        pool._finish(1,False,None)
        self.assertTrue(pool._stop)
        self.assertFalse(pool._reserve(0))
        # The exiting lanes can disappear before the supervisor wakes.
        pool._lane_names.clear()
        pool._idle.clear()
        self.assertEqual(pool.run()['reason'],'idle')

    def test_pending_deadline_prevents_idle_stop(self):
        pool=self.fixture()
        pool._finish(0,False,None)
        pool._finish(1,False,5)
        self.assertFalse(pool._stop)

    def test_durable_claim_prevents_idle_stop(self):
        pool=self.fixture()
        pool.claims.observe('claimed','source','source-fixture','token-fixture')
        pool._finish(0,False,None)
        pool._finish(1,False,None)
        self.assertFalse(pool._stop)

    def test_real_work_resets_idle_grace_window(self):
        pool=self.fixture()
        pool.idle_seconds=10
        pool._finish(0,True,None)
        pool._finish(1,False,None)
        self.assertFalse(pool._stop)
