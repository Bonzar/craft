import datetime as dt
import fcntl
from pathlib import Path
import sqlite3
import tempfile
import unittest
from resume_checkpoint import admit,checkpoint,source_fingerprint

NOW=dt.datetime(2026,11,29,tzinfo=dt.timezone.utc)
PAST='2026-11-28T23:58:00+00:00'
class ResumeCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.stage=tempfile.TemporaryDirectory();self.addCleanup(self.stage.cleanup)
        self.path=Path(self.stage.name)/'fixture.sqlite3'
        self.lock=self.path.with_suffix('.sqlite3.worker.lock');self.lock.touch()
        self.turns=['Первая реплика','Вторая реплика','Третья реплика','Следующая ещё не отправлена']
        with sqlite3.connect(self.path) as c:
            c.executescript('CREATE TABLE memory_message_receipts(session_id,message_id,payload,event_id);'
              'CREATE TABLE memory_raw_events(id,prompt,actor,source,scope);'
              'CREATE TABLE memory_event_positions(event_id,position);'
              'CREATE TABLE memory_capture_jobs(id,event_id,status);'
              'CREATE TABLE memory_thought_work(thought_id,action,status,attempts,lease_token,lease_until,available_at,desired_generation,completed_generation);')
            for i,t in enumerate(self.turns[:3]):
                cid='test-event-'+str(i);scope='kompus-sequential'
                c.execute('INSERT INTO memory_message_receipts VALUES (?,?,?,?)',(scope,f'{scope}-{i:02}',source_fingerprint(i,t),cid))
                c.execute('INSERT INTO memory_raw_events VALUES (?,?,?,?,?)',(cid,t,'synthetic-eval-user',f'urn:assertion-memory-eval:{scope}:{i}',scope))
                c.execute('INSERT INTO memory_event_positions VALUES (?,?)',(cid,i))
                c.execute('INSERT INTO memory_capture_jobs VALUES (?,?,?)',(cid,cid,'completed'))
            c.execute('INSERT INTO memory_thought_work VALUES (?,?,?,?,?,?,?,?,?)',
                      ('target','consolidate','running',2,'fixture-token',PAST,PAST,2,1))
            c.execute('INSERT INTO memory_thought_work VALUES (?,?,?,?,?,?,?,?,?)',
                      ('other','refresh','completed',1,None,None,PAST,1,1))
    def digest(self):return checkpoint(self.path,self.turns)['checkpoint']
    def apply(self,digest,eligible=lambda db,thought:thought=='target'):
        return admit(self.path,self.turns,digest,3,eligible=eligible,now=NOW)
    def work(self):
        with sqlite3.connect(self.path) as c:return c.execute('SELECT thought_id,status,attempts,lease_token FROM memory_thought_work ORDER BY thought_id').fetchall()
    def test_exact_expired_item_is_requeued_without_accepting_any_source_again(self):
        stamp=self.digest();prefix=self.apply(stamp)
        self.assertEqual(prefix,['test-event-0','test-event-1','test-event-2'])
        self.assertEqual(self.work(),[('other','completed',1,None),('target','pending',2,None)])
        with sqlite3.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM memory_message_receipts').fetchone()[0],3)
        with self.assertRaises(AssertionError):self.apply(stamp)
    def test_live_flock_prevents_even_an_expired_lease(self):
        with self.lock.open('rb') as fd:
            fcntl.flock(fd,fcntl.LOCK_EX)
            with self.assertRaisesRegex(AssertionError,'ordinary lock'):self.apply(self.digest())
        self.assertEqual(self.work()[1][1:],('running',2,'fixture-token'))
    def test_live_lease_exhausted_retry_and_wrong_cohort_refuse(self):
        with self.assertRaisesRegex(AssertionError,'outside'):self.apply(self.digest(),eligible=lambda *_:False)
        for key,value,match in [('lease_until','2026-11-30T00:00:00+00:00','still live'),('attempts',3,'exhausted')]:
            with sqlite3.connect(self.path) as c:
                c.execute('UPDATE memory_thought_work SET lease_until=?,attempts=2 WHERE thought_id=?',(PAST,'target'))
                c.execute(f'UPDATE memory_thought_work SET {key}=? WHERE thought_id=?',(value,'target'))
            with self.assertRaisesRegex(AssertionError,match):self.apply(self.digest())
            self.assertEqual(self.work()[1][1],'running')
    def test_changed_receipt_or_checkpoint_fails_before_changes(self):
        stamp=self.digest()
        with sqlite3.connect(self.path) as c:
            c.execute("UPDATE memory_raw_events SET prompt='different' WHERE id='test-event-1'")
        with self.assertRaisesRegex(AssertionError,'prefix differs'):self.apply(stamp)
        self.assertEqual(self.work()[1][1],'running')
    def test_replaced_lease_invalidates_prior_checkpoint(self):
        stamp=self.digest()
        with sqlite3.connect(self.path) as c:
            c.execute("UPDATE memory_thought_work SET lease_token='different' WHERE thought_id='target'")
        with self.assertRaisesRegex(AssertionError,'checkpoint changed'):self.apply(stamp)
        self.assertEqual(self.work()[1][1],'running')
