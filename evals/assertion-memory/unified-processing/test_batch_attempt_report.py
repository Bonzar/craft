import sqlite3
import unittest
from batch_attempt_report import read_batch

class InspectionTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE memory_capture_batches(batch_id TEXT PRIMARY KEY,state TEXT,error_code TEXT);
        CREATE TABLE memory_capture_batch_members(batch_id TEXT,ordinal INTEGER,event_id TEXT);
        CREATE TABLE memory_capture_jobs(event_id TEXT,status TEXT,phase TEXT);
        INSERT INTO memory_capture_batches VALUES('a','completed',NULL);
        INSERT INTO memory_capture_batch_members VALUES('a',0,'raw-private-id');
        INSERT INTO memory_capture_jobs VALUES('raw-private-id','completed','done');
        """)
    def test_legacy_is_not_confused_with_no_error(self):
        result=read_batch(self.db,'a')
        self.assertEqual(result['save_audit'],'not_recorded')
        self.assertEqual(result['attempts'],[])
        self.assertNotIn('private',str(result))
    def test_two_attempts_preserve_root_order_and_version_evidence(self):
        self.db.executescript("""
        CREATE TABLE memory_capture_batch_attempt_events(
            id INTEGER PRIMARY KEY,batch_id TEXT,attempt INTEGER,stage TEXT,outcome TEXT,
            category TEXT,expected_version INTEGER,observed_version INTEGER);
        INSERT INTO memory_capture_batch_attempt_events VALUES
            (1,'a',1,'publication','rolled_back','version_conflict',1,2),
            (2,'a',1,'scheduler','requeued','verified_rollback',NULL,NULL),
            (3,'a',2,'publication','committed',NULL,NULL,NULL),
            (4,'b',2,'model','blocked','someone_elses_detail',NULL,NULL);
        """)
        result=read_batch(self.db,'a')
        self.assertEqual(result['save_audit'],'recorded')
        self.assertEqual([x['attempt'] for x in result['attempts']],[1,2])
        self.assertEqual([x['outcome'] for x in result['attempts'][0]['save']],['rolled_back','requeued'])
        self.assertEqual(result['attempts'][0]['save'][0]['observed_version'],2)
        self.assertNotIn('someone_elses_detail',str(result))
    def test_unknown_id_is_a_distinct_error(self):
        with self.assertRaises(LookupError):
            read_batch(self.db,'missing')

if __name__=='__main__': unittest.main()

class ModelJoinTest(unittest.TestCase):
    def test_exact_batch_and_attempt_join(self):
        from batch_attempt_report import join_model_records
        source={'batch_id':'batch-a','attempts':[{'attempt':1,'save':[{'stage':'write'}],'model':[]}]}
        true={'batch_id':'batch-a','batch_attempt':1,'session':'autocapture-fictional-demo','stage':'model'}
        rows=[{**true,'seq':1,'role':'reviewer','output':{'accepted':[0]}},
              {**true,'seq':2,'batch_attempt':2,'role':'generator','output':{'thoughts':[]}},
              {**true,'batch_id':'other','output':'must not appear'},
              {**true,'session':'autocapture-fictional-other','output':'must not appear'},
              {**true,'batch_attempt':0,'output':'must not appear'},
              {**true,'seq':0,'operation':'construct','output':{'thoughts':['synthetic']}}]
        out=join_model_records(source,'autocapture-fictional-demo',rows)
        self.assertEqual([x['seq'] for x in out['attempts'][0]['model']],[0,1])
        self.assertEqual(out['attempts'][0]['save'],[{'stage':'write'}])
        self.assertEqual(out['attempts'][1]['model'][0]['role'],'generator')
        self.assertNotIn('must not appear',str(out))
    def test_ordinary_session_rejected_even_with_matching_batch(self):
        from batch_attempt_report import join_model_records
        with self.assertRaises(ValueError):
            join_model_records({'batch_id':'a','attempts':[]},'actual-session',[])
