from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import time
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ..app_server_transcript import main, record_native_turn, start
from ..database_clear import STATE


class AppServerTranscriptTest(unittest.TestCase):
    def setUp(self):
        self.database=Path(self.enterContext(TemporaryDirectory()))/'capture.sqlite3'
        self.db=sqlite3.connect(self.database)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE memory_raw_events(id TEXT PRIMARY KEY,prompt,recorded_at);
            INSERT INTO memory_raw_events VALUES('replica-1','Кампус открыт','fixed');
            CREATE TABLE memory_capture_jobs(id TEXT PRIMARY KEY,event_id,phase,status);
            INSERT INTO memory_capture_jobs VALUES('job-1','replica-1','extract','failed');
        """)
        self.env={'ASSERTION_APP_SERVER_VISIBLE_TRANSCRIPT':'1','ASSERTION_APP_SERVER_TRANSCRIPT_TEXT':'1'}

    def cli(self, *args, text=True, database=None):
        dest=StringIO()
        with patch('sys.argv',['app_server_transcript','--database',str(database or self.database),*args]+(['--include-text'] if text else [])),redirect_stdout(dest):
            main()
        return json.loads(dest.getvalue())

    def test_exact_job_and_replica_readback_after_failed_terminal(self):
        with patch.dict(os.environ,self.env):
            attempt=start(self.database,'replica-1')
            self.assertIsNotNone(attempt)
            attempt.append('cycle_started','cycle','lifecycle')
            class Wire:
                def call(self,name,params):
                    return {'turn':{'id':'private-turn-id'}}
                def events(self):
                    yield 'item/completed',{'threadId':'thread','turnId':'private-turn-id',
                        'item':{'id':'untrusted','type':'reasoning','text':'private hidden reasoning'}}
                    yield 'item/completed',{'threadId':'foreign','turnId':'private-turn-id',
                        'item':{'id':'untrusted','type':'agentMessage','phase':'commentary','text':'foreign text'}}
                    yield 'item/completed',{'threadId':'thread','turnId':'private-turn-id',
                        'item':{'id':'item','type':'agentMessage','phase':'commentary','text':'Проверяю. token=secret-123; '+chr(34)+'api_key'+chr(34)+': '+chr(34)+'short quoted secret'+chr(34)}}
                    yield 'turn/completed',{'threadId':'thread','turn':{
                        'id':'private-turn-id','status':'failed','items':[],
                        'error':{'message':'raw upstream error','codexErrorInfo':'unauthorized'}}}
            @record_native_turn
            def run(session,request):
                session.wire.call('turn/start',{'threadId':'thread'})
                list(session.wire.events())
                raise RuntimeError('fixture failed after terminal')
            session=SimpleNamespace(wire=Wire(),role='generator',thread='thread',
                         stats={'visible_transcript':attempt,'turn_ids':{'thread':[]}})
            with self.assertRaises(RuntimeError):
                run(session,{'operation':'construct'})
            attempt.append('cycle_failed','cycle','lifecycle')
            attempt.save()
        a=self.cli('--job-id','job-1')
        b=self.cli('--replica-id','replica-1')
        self.assertEqual(a,b)
        self.assertEqual(a['source_text'],'Кампус открыт')
        self.assertEqual(len(a['app_server_attempts']),1)
        seq=a['app_server_attempts'][0]['events']
        self.assertEqual([event['kind'] for event in seq],
                         ['cycle_started','turn_requested','turn_accepted','assistant','turn_completed','cycle_failed'])
        self.assertEqual(seq[4]['category'],'unauthorized')
        self.assertIn('Проверяю.',seq[3]['text'])
        for hidden in ('private-turn-id','raw upstream error','secret-123','private hidden reasoning','foreign text','short quoted secret'):
            self.assertNotIn(hidden,json.dumps(a,ensure_ascii=False))
        self.db.execute(f'CREATE TABLE {STATE}(singleton,revision)')
        self.db.execute(f'INSERT INTO {STATE} VALUES(1,?)',('f'*32,))
        self.db.commit()
        self.assertEqual(self.cli('--job-id','job-1')['app_server_attempts'],[])

    def test_retains_distinct_attempts_and_disabled_mode_has_no_writer(self):
        with patch.dict(os.environ,{},clear=True):
            self.assertIsNone(start(self.database,'replica-1'))
        ids=[]
        with patch.dict(os.environ,self.env):
            for kind in ('cycle_failed','cycle_completed'):
                attempt=start(self.database,'replica-1')
                ids.append(attempt.id)
                attempt.append(kind,'cycle','lifecycle')
                attempt.save()
        results=self.cli('--job-id','job-1')['app_server_attempts']
        self.assertEqual({r['attempt_id'] for r in results},set(ids))

    def test_early_failure_and_nonterminal_turn(self):
        with patch.dict(os.environ,self.env):
            attempt=start(self.database,'replica-1')
            attempt.append('cycle_started','cycle','lifecycle')
            class Wire:
                def call(self,*_):
                    raise EOFError('raw failure')
                def events(self):
                    raise AssertionError
            @record_native_turn
            def run(session,request):
                session.wire.call('turn/start',{'threadId':'thread'})
            session=SimpleNamespace(wire=Wire(),role='generator',thread='thread',
                         stats={'visible_transcript':attempt,'turn_ids':{'thread':[]}})
            with self.assertRaises(EOFError):
                run(session,{'operation':'construct'})
            attempt.append('cycle_failed','cycle','lifecycle')
            attempt.save()
        seq=self.cli('--job-id','job-1')['app_server_attempts'][0]['events']
        self.assertEqual([event['kind'] for event in seq],
                         ['cycle_started','turn_requested','turn_terminal_unobserved','cycle_failed'])
        self.assertNotIn('raw failure',json.dumps(seq))

    def test_exact_first_terminal_survives_excerpt_bound(self):
        with patch.dict(os.environ,self.env):
            attempt=start(self.database,'replica-1')
            for _ in range(30):
                attempt.append('assistant','generator','construct',phase='commentary',text='a '*400)
            attempt.append('turn_completed','reviewer','verify', status='failed',category='sandboxError')
            attempt.append('cycle_failed','cycle','lifecycle')
            attempt.save()
        a=self.cli('--job-id','job-1')['app_server_attempts'][0]
        self.assertTrue(a['truncated'])
        self.assertEqual(a['cycle_status'],'failed')
        self.assertEqual(a['first_failure']['category'],'sandboxError')
        self.assertEqual(a['first_failure']['role'],'reviewer')

    def test_attestation_rejects_unbound_copy_even_with_copied_receipts(self):
        with self.assertRaises(SystemExit):
            self.cli('--job-id','job-1')
        with patch.dict(os.environ,self.env):
            a=start(self.database,'replica-1')
            a.append('cycle_failed','cycle','lifecycle')
            a.save()
        copy=self.database.with_name('unconfigured.sqlite3')
        shutil.copy(self.database,copy)
        shutil.copytree(str(self.database)+'.app-server-transcripts',
                        str(copy)+'.app-server-transcripts')
        with self.assertRaises(SystemExit):
            self.cli('--job-id','job-1',database=copy)
        backup=Path(str(self.database)+'.backup')
        os.replace(self.database,backup)
        shutil.copy(backup,self.database)
        with self.assertRaises(SystemExit):
            self.cli('--job-id','job-1')

    def test_text_defaults_off_separately_for_writer_and_reader(self):
        from ..app_server_transcript import observe_item
        with patch.dict(os.environ,{'ASSERTION_APP_SERVER_VISIBLE_TRANSCRIPT':'1'},clear=True):
            a=start(self.database,'replica-1')
            observe_item(a,'generator','construct',{'type':'agentMessage','phase':'final_answer',
                                                   'text':'not stored without writer text opt-in'})
            a.append('cycle_failed','cycle','lifecycle')
            a.save()
        a=self.cli('--job-id','job-1',text=False)
        self.assertIsNone(a['source_text'])
        self.assertNotIn('text',a['app_server_attempts'][0]['events'][0])
        a=self.cli('--job-id','job-1')
        self.assertEqual(a['source_text'],'Кампус открыт')
        self.assertNotIn('text',a['app_server_attempts'][0]['events'][0])

    def test_ttl_unlinked_pending_clear_and_current_failure(self):
        directory=Path(str(self.database)+'.app-server-transcripts')
        def save():
            a=start(self.database,'replica-1')
            a.append('turn_completed','generator','construct',status='failed',category='other')
            a.save()
            return a.id
        with patch.dict(os.environ,self.env):
            expired=save()
            old=next(directory.glob('*'+expired+'.json'))
            ago=time.time()-100000
            os.utime(old,(ago,ago))
            self.assertEqual(self.cli('--job-id','job-1')['app_server_attempts'],[])
            pending=directory/('.pending-'+'c'*32)
            pending.touch(mode=0o600)
            unrelated=directory/'keep-me'
            unrelated.touch()
            forged=directory/('.pending-'+'d'*32)
            forged.symlink_to(unrelated)
            self.assertTrue(self.cli('--prune',text=False)['pruned'])
            self.assertFalse(old.exists())
            self.assertFalse(pending.exists())
            self.assertTrue(forged.is_symlink())
            prior=save()
            self.db.execute(f'CREATE TABLE {STATE}(singleton,revision)')
            self.db.execute(f'INSERT INTO {STATE} VALUES(1,?)',('f'*32,))
            self.db.commit()
            self.assertEqual(self.cli('--job-id','job-1')['app_server_attempts'],[])
            current=save()
            self.assertFalse(list(directory.glob('*'+prior+'.json')))
            out=self.cli('--job-id','job-1')['app_server_attempts']
            self.assertEqual(out[0]['attempt_id'],current)
            self.assertEqual(out[0]['first_failure']['category'],'other')
            self.assertTrue(unrelated.exists())
