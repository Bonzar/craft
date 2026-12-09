import datetime as dt
import io
import unittest
from contextlib import redirect_stdout
from worker_drain import emit, settle

def stamp(t):return dt.datetime.fromtimestamp(t,dt.timezone.utc).isoformat()

class WorkerDrainTest(unittest.TestCase):
    def setUp(self):
        self.clock=100
        self.calls=0
        self.events=[]
        self.sleeps=[]
        self.row=dict(lane='raw',identity='fixture-secret-id',position=0,phase='extract',
                      status='waiting_model',attempts=0,available_at=stamp(100),lease_until=None,error=None)

    def run_to_terminal(self, fn, limit=3):
        def worker():
            self.calls+=1
            fn()
        def observe(stage,rows,_time):self.events.append((stage,tuple(r['status'] for r in rows)))
        def sleep(seconds):
            self.sleeps.append(seconds)
            self.clock+=seconds
        settle(lambda:[self.row.copy()],worker,observe,now=lambda:self.clock,sleep=sleep,attempts_limit=limit)

    def test_same_row_count_but_retry_due_later_then_success(self):
        def step():
            if self.calls==1:
                self.row.update(status='pending',attempts=1,available_at=stamp(107),error='ModelError: arbitrary secret text')
            else:self.row.update(status='completed',phase='done')
        self.run_to_terminal(step)
        self.assertEqual(self.calls,2)
        self.assertEqual(self.sleeps,[7])
        self.assertIn(('backoff',('pending',)),self.events)

    def test_due_work_no_progress_is_not_retry_backoff(self):
        with self.assertRaisesRegex(AssertionError,'without advancing due'):
            self.run_to_terminal(lambda:None)
        self.assertEqual(self.calls,1)
        self.assertEqual(self.sleeps,[])
        self.assertIn(('no_due_progress',('waiting_model',)),self.events)

    def test_failed_and_origin_block_never_treated_as_success(self):
        for state in ('failed','waiting_origin'):
            self.row.update(status=state)
            with self.assertRaises(AssertionError):self.run_to_terminal(lambda:None)
        self.assertEqual(self.calls,0)

    def test_worker_exception_is_classified_without_exception_detail(self):
        def step():raise RuntimeError('token and arbitrary source prompt')
        with self.assertRaisesRegex(AssertionError,'raised before settling') as e:self.run_to_terminal(step)
        self.assertNotIn('token',str(e.exception))
        self.assertIn(('worker_raised_RuntimeError',('waiting_model',)),self.events)

    def test_diagnostics_omit_ids_and_last_error_text(self):
        self.row.update(status='pending',attempts=1,available_at=stamp(107),
                        error='ModelError: model timeout token and arbitrary text')
        out=io.StringIO()
        with redirect_stdout(out):emit('backoff',[self.row],100,0)
        self.assertIn('ModelError',out.getvalue())
        self.assertIn('timeout',out.getvalue())
        self.assertNotIn('token',out.getvalue())
        self.assertNotIn(self.row['identity'],out.getvalue())
        self.assertNotIn('arbitrary',out.getvalue())
