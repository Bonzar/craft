import hashlib
import json
from pathlib import Path
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from prototypes.assertion_memory.turn_source.capture_repair import ReadBroker, RepairDenied, Session, review_fixture
from prototypes.assertion_memory.turn_source.offline_test_process import OfflineTestProcess


class SealedCaptureRepair(TestCase):
    def test_durable_publication_only_after_same_process_repair_and_independent_check(self):
        fixture=Path(__file__).with_name('capture_app_server_fixture.py').resolve()
        for mode in ('accept','reject','malicious-feedback'):
            with self.subTest(mode=mode), sqlite3.connect(':memory:') as db:
                db.execute('CREATE TABLE publications (caption TEXT)')
                records=[{'role':'user','text':'Fictional materials'}]
                target = hashlib.sha256(json.dumps(records,sort_keys=True,separators=(',',':')).encode()).hexdigest()
                def generate():
                    return json.loads(review_fixture(('/usr/bin/python3',str(fixture),mode),
                        OfflineTestProcess(),records=records,instructions='Construct a faithful batch.',
                        schema={'type':'object'}))
                if mode=='accept':
                    original=Session.turn
                    def mutate_after_construct(session, packet, schema, **kwargs):
                        result=original(session,packet,schema,**kwargs)
                        if packet['operation']=='construct':
                            records.append({'role':'user','text':'Not part of sealed input'})
                        return result
                    with patch.object(Session,'turn',mutate_after_construct):
                        accepted=generate()
                    self.assertEqual(len(records),2)
                    self.assertEqual((accepted['claim'],accepted['prefix']),('complete',target))
                    with db:
                        db.executemany('INSERT INTO publications VALUES(?)',[('fictional first',),('fictional second',)])
                    self.assertEqual(db.execute('SELECT count(*) FROM publications').fetchone()[0],2)
                else:
                    reason=('bounded repair did not pass' if mode=='reject' else 'invalid independent verdict')
                    with self.assertRaisesRegex(RepairDenied,reason):
                        generate()
                    self.assertEqual(db.execute('SELECT count(*) FROM publications').fetchone()[0],0)

    def test_removing_broker_seal_fails_actual_process_security_assertion(self):
        fixture=Path(__file__).with_name('capture_app_server_fixture.py').resolve()
        with patch.object(ReadBroker,'seal',lambda _:None):
            with self.assertRaisesRegex(EOFError,'App-server exited before replying'):
                review_fixture(('/usr/bin/python3',str(fixture),'accept'),OfflineTestProcess(),
                    records=[{'role':'user','text':'Fictional'}],instructions='Use only the capture.',
                    schema={'type':'object'})

    def test_ordinary_capture_worker_accepts_only_proven_atomic_repair(self):
        from unittest.mock import patch
        from prototypes.assertion_memory.capture_batch import run_next
        from prototypes.assertion_memory.mcp_server import ServiceConfig
        from prototypes.assertion_memory.tests.test_capture_batch import CaptureBatchTest
        from prototypes.assertion_memory.turn_source.capture_repair import OfflineCapturePipeline
        for outcome, wanted in (('accept','completed'),('reject','blocked'),('unknown','blocked')):
            with self.subTest(outcome=outcome):
                fixture=Path(__file__).with_name('capture_app_server_fixture.py').resolve()
                t=CaptureBatchTest()
                t.setUp()
                try:
                    texts=('Fictional workshop stores the gauge in cabinet A.',
                           'Fictional laboratory uses the backup room on Fridays.')
                    rows=[self_row|{'role':'user','actor_id':'fiction-user','text':text}
                          for self_row,text in zip(t.messages,texts,strict=True)]
                    t.capture(rows)
                    def no_legacy(*_):
                        raise AssertionError('activated repair may not call the legacy provider')
                    with patch.object(ServiceConfig,'components',lambda *_:(no_legacy,None,'fixture')):
                        self.assertTrue(run_next(t.config,t.store,lambda:False,
                            offline_repair=OfflineCapturePipeline(('/usr/bin/python3',str(fixture),
                                                                   'pipeline-'+outcome))))
                    self.assertEqual(t.status()[0],wanted)
                    saved={row.text for row in t.service.thoughts.list_thoughts()}
                    self.assertEqual(saved,set(texts) if wanted=='completed' else set())
                    with t.store.transaction() as db:
                        stages=dict(db.execute('SELECT stage,count(*) FROM memory_thought_model_calls GROUP BY stage'))
                        self.assertEqual(stages.get('Construct thoughts for multiple source messages'),1 if outcome=='unknown' else 2)
                        self.assertEqual(stages.get('Verify source thought batch',0),0 if outcome=='unknown' else 2)
                        self.assertEqual(db.execute("SELECT count(*) FROM memory_thought_runs WHERE "
                            "operation='source_model_batch_repair'").fetchone()[0], int(outcome!='unknown'))
                finally:
                    t.doCleanups()

    def test_reviewer_rejects_tampered_snapshot_before_second_process(self):
        from prototypes.assertion_memory.model import ModelRequest
        from prototypes.assertion_memory.turn_source.capture_repair import OfflineCapturePipeline
        pipeline=OfflineCapturePipeline(('/usr/bin/python3','unused'))
        # A captured catalog compared before launching any independent provider.
        pipeline._generator=object()
        pipeline._snapshot=b'[{"fragment_texts":["admitted"]}]'
        request=ModelRequest('Verify source thought batch',[{'fragment_texts':['unadmitted']}],'frozen')
        with patch.object(pipeline,'_wire',side_effect=AssertionError('must not create reviewer')):
            with self.assertRaisesRegex(RepairDenied,'differs from frozen capture'):
                pipeline.verify(request)
