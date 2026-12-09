from hashlib import sha256
import json
import sqlite3
import unittest

from prototypes.assertion_memory.queue_card_context import project_queue_cards


class QueueCardContext(unittest.TestCase):
    def test_persisted_questions_and_exact_maintenance_versions_only(self):
        with sqlite3.connect(':memory:') as db:
            db.executescript("""
                CREATE TABLE memory_interactive_queries(id,request_key,arguments);
                CREATE TABLE memory_thought_work(thought_id,desired_version);
                CREATE TABLE memory_thought_versions(thought_id,version,PRIMARY KEY(thought_id,version));
                INSERT INTO memory_thought_versions VALUES('t/id',2),('t/id',3),('t/id',1);
                INSERT INTO memory_thought_work VALUES('t/id',2),('missing',4);
            """)
            generated = lambda identity, version: (
                'capture-thought-' + sha256(f'{identity}:{version}'.encode()).hexdigest() + '-0')
            for identity, key, args in [
                ('direct', 'caller-key', {'query':'  Literal <question>?  ', 'source_thought':['t/id',3],
                                          'secret':'must not leave the queue'}),
                ('derived', generated('t/id',2), {'query':'What next?', 'source_thought':['t/id',2]}),
                ('missing', generated('missing',4), {'query':'Where?', 'source_thought':['missing',4]}),
                ('malformed', generated('t/id',1), {'query':'Malformed?', 'source_thought':['t/id',True]}),
            ]:
                db.execute('INSERT INTO memory_interactive_queries VALUES(?,?,?)',(identity,key,json.dumps(args)))
            questions = [{'id':key} for key in ('direct','derived','missing','malformed','outside-page')]
            work = [{'id':'t/id','phase':'consolidate'}, {'id':'t/id','phase':'refresh'}, {'id':'missing'}]
            source = [{'id':'capture','preview_revision':'kept'}]
            project_queue_cards(db,{'queues':[{'id':lane,'items':items} for lane,items in
                [('interactive',questions),('maintenance',work),('source',source)]]})
        self.assertEqual(questions,[
            {'id':'direct','question_text':'  Literal <question>?  '},
            {'id':'derived','question_text':'What next?','thought_node_id':'thought-version:t%2Fid:2'},
            {'id':'missing','question_text':'Where?'},
            {'id':'malformed','question_text':'Malformed?'},
            {'id':'outside-page'},
        ])
        self.assertEqual([row.get('thought_node_id') for row in work],
                         ['thought-version:t%2Fid:2','thought-version:t%2Fid:2',None])
        self.assertEqual(source,[{'id':'capture','preview_revision':'kept'}])

    def test_older_projection_remains_usable_without_context_schema(self):
        with sqlite3.connect(':memory:') as db:
            document = {'queues':[{'id':'interactive','items':[{'id':'one'}]}]}
            project_queue_cards(db,document)
        self.assertEqual(document,{'queues':[{'id':'interactive','items':[{'id':'one'}]}]})

    def test_owner_http_uses_history_manifest_then_exact_node_revision(self):
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import time
        from types import SimpleNamespace
        from starlette.testclient import TestClient
        from prototypes.assertion_memory.browser_api.app import create_app
        from prototypes.assertion_memory.browser_api.browser_owner_api import configured_browser_api
        from prototypes.assertion_memory.query_jobs import QueryJobs
        from prototypes.assertion_memory.queue import CaptureQueue
        from prototypes.assertion_memory.thought_worker_queue import ThoughtWorkQueue
        from prototypes.assertion_memory.service import MemoryService
        from prototypes.assertion_memory.storage import MemoryStore
        from prototypes.assertion_memory.thought_runtime import initialize_empty
        from prototypes.assertion_memory.thought_store import ThoughtStore

        root=Path(self.enterContext(TemporaryDirectory())).resolve()
        db=root/'memory.sqlite'
        store=self.enterContext(MemoryStore(db))
        self.assertTrue(initialize_empty(store))
        MemoryService(store).capture_message('fixture','one','tester','user','RAW SOURCE MUST NOT LEAK',1,'fixture')
        thoughts=ThoughtStore(store)
        old=thoughts.publish('Exact archived answer.',thought_id='card')
        thoughts.publish('A retained claim with the archived answer as its basis.',
                         bases=[{'thought_id':'card','version':old.version}])
        thoughts.publish('A newer answer.',thought_id='card',expected_version=old.version)
        QueryJobs(db,None,None)._init()
        ThoughtWorkQueue(CaptureQueue(store)).enqueue([old])
        key='capture-thought-'+sha256(b'card:1').hexdigest()+'-0'
        with store.transaction(write=True) as conn:
            conn.execute("""INSERT INTO memory_interactive_queries
                (id,request_key,arguments,state,created) VALUES(?,?,?,?,?)""",
                ('generated',key,json.dumps({'query':'What was the original answer?',
                    'source_thought':['card',1],'private':'INTERNAL ARGUMENT MUST NOT LEAK'}),'queued',1.0))
        meta={'release_version':'assertion-memory-v0.0.42','generation':'a'*64,
              'processing_session_ids':('fixture',),'model_configured':True,
              'interactive_enabled':True,'auto_process_fresh_mac':False}
        dashboard=SimpleNamespace(stage='test',db=db,metadata=lambda:meta,release_lease=nullcontext)
        origin='https://owner.queue.test'
        app=create_app(db,root/'reader',password='synthetic-owner-password',public_origin=origin,
                       browser_owner_api=configured_browser_api(dashboard))
        client=self.enterContext(TestClient(app,base_url=origin))
        path='/api/v1/capabilities?queue_status=1&limit=50&offset=0'
        self.assertEqual(client.get(path).status_code,401)
        self.assertEqual(client.post('/api/v1/session',headers={'origin':origin},
                            json={'password':'synthetic-owner-password'}).status_code,200)
        self.assertEqual(client.get(path,headers={'origin':'https://foreign.test'}).status_code,403)
        result=client.get(path)
        self.assertEqual(result.status_code,200)
        self.assertNotIn('MUST NOT LEAK',result.text)
        items={q['id']:q['items'] for q in result.json()['queues']}
        self.assertIn('preview_revision',items['source'][0])
        self.assertEqual(items['interactive'][0]['question_text'],'What was the original answer?')
        pin=items['interactive'][0]['thought_node_id']
        self.assertEqual(pin,'thought-version:card:1')
        self.assertEqual(items['maintenance'][0]['thought_node_id'],pin)
        # The stock node-card route accepts only a pinned revision, not history=1.
        self.assertEqual(client.get(f'/api/v1/nodes/{pin}?history=1&limit=240').status_code,400)
        for _ in range(40):
            graph=client.get('/api/v1/graph?mode=current&history=1')
            if graph.status_code!=202:break
            time.sleep(.05)
        self.assertEqual(graph.status_code,200)
        revision=graph.json()['revision']
        card=client.get(f'/api/v1/nodes/{pin}',params={'revision':revision,'offset':0,'limit':240})
        self.assertEqual(card.status_code,200)
        self.assertEqual((card.json()['id'],card.json()['revision'],card.json()['text']),
                         (pin,revision,'Exact archived answer.'))
