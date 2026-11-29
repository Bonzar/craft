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
        from prototypes.assertion_memory.turn_source.capture_repair import OfflineCapturePipeline, RepairLimits
        cases=(('local-reject-third','completed',None,3,4),
               ('local-reject-exhausted','partial','batch_RepairBudgetExceeded',3,4),('local-reject','completed',None,1,2),
               ('local-reject-forged','partial','batch_RepairUngroundedFeedback',0,1),
               ('local-reject-swapped','partial','batch_RepairRegression',1,1),
               ('local-reject-excluded','completed',None,1,2),
               ('local-reject-ambiguous','partial','batch_RepairUngroundedFeedback',0,1),('accept','completed',None,2,3),('third-accept','completed',None,3,4),('multi','completed',None,4,5),('drop','completed',None,3,4),
               ('reject','partial','batch_RepairBudgetExceeded',3,4),
               ('unknown','blocked','batch_RepairProviderUncertain',0,0),
               ('stall','partial','batch_RepairBudgetExceeded',3,4),
               ('budget','partial','batch_RepairBudgetExceeded',1,2),
               ('ungrounded','partial','batch_RepairUngroundedFeedback',0,1),
               ('invalid-span','partial','batch_RepairUngroundedFeedback',0,1),
               ('regression','partial','batch_RepairRegression',1,1),
               ('forbidden','partial','batch_RepairForbiddenTool',1,1),
               ('reviewer-forbidden','partial','batch_RepairForbiddenTool',0,1),
               ('invalid-review','partial','batch_RepairInvalidReviewer',0,1),
               ('partial','partial','batch_RepairBudgetExceeded',1,2),
               ('unknown-after-repair','partial','batch_RepairProviderUncertain',1,1))
        for outcome,wanted,code,repairs,checks in cases:
            with self.subTest(outcome=outcome):
                fixture=Path(__file__).with_name('capture_app_server_fixture.py').resolve()
                t=CaptureBatchTest()
                t.setUp()
                try:
                    texts=('Fictional workshop stores the gauge in cabinet A.',
                           'Fictional laboratory uses the backup room on Fridays.')
                    rows=[self_row|{'role':'user','actor_id':'fiction-user','text':text}
                          for self_row,text in zip(t.messages,texts,strict=True)]
                    receipts=t.capture(rows)['receipts']
                    def no_legacy(*_):
                        raise AssertionError('activated repair may not call the legacy provider')
                    limits=RepairLimits(per_thought=1) if outcome in ('budget','partial') else RepairLimits()
                    session=OfflineCapturePipeline(('/usr/bin/python3',str(fixture),
                                                    'pipeline-'+outcome),limits=limits)
                    with patch.object(ServiceConfig,'components',lambda *_:(no_legacy,None,'fixture')):
                        self.assertTrue(run_next(t.config,t.store,lambda:False,offline_repair=session))
                        self.assertFalse(run_next(t.config,t.store,lambda:False,offline_repair=session))
                    self.assertEqual(tuple(t.status()),(wanted,code))
                    saved={row.text for row in t.service.thoughts.list_thoughts()}
                    expected=(set(texts) if wanted=='completed' else
                              ({texts[0]} if outcome in ('partial','unknown-after-repair','regression','local-reject-exhausted','local-reject-forged','local-reject-swapped') else set()))
                    self.assertEqual(saved,expected)
                    if outcome.startswith('local-reject'):
                        bound={text: receipt['event']['id'] for text,receipt in zip(texts,receipts,strict=True)}
                        for thought in t.service.thoughts.list_thoughts():
                            self.assertEqual({basis['event_id'] for basis in thought.bases},
                                             {bound[thought.text]})
                    self.assertEqual(session._rounds,repairs)
                    if outcome in ('local-reject-third','local-reject-exhausted'):
                        self.assertEqual(session._repairs,{('source_1',0):0,('source_2',0):3})
                    if outcome=='third-accept':
                        self.assertEqual(session._repairs,{('source_1',0):0,('source_2',0):3})
                    if outcome=='multi':
                        self.assertEqual(session._repairs,{('source_1',0):2,('source_2',0):2})
                    if outcome=='drop':
                        self.assertEqual(session._repairs,{('source_1',0):1,('source_1',1):2,('source_2',0):0})
                        self.assertEqual(session._slots['source_1'],[('source_1',1)])
                    if outcome=='stall':
                        self.assertGreaterEqual(session.duplicate_objections,2)
                    with t.store.transaction() as db:
                        stages=dict(db.execute('SELECT stage,count(*) FROM memory_thought_model_calls GROUP BY stage'))
                        self.assertEqual(stages.get('Verify source thought batch',0),checks)
                        if outcome in ('local-reject-third','local-reject-exhausted'):
                            self.assertEqual(stages.get('Verify thought',0),5)  # sibling once; challenged four times
                    event_id=receipts[1]['event']['id']
                    from prototypes.assertion_memory.thought_status import job
                    details=job(t.service,event_id,None)
                    if wanted=='partial':
                        self.assertEqual(details['capture_review']['status'],'partial')
                        self.assertEqual(details['capture_review']['reason'],code)
                        self.assertTrue(details['capture_review']['unverified_draft'])
                        self.assertFalse(details['capture_review']['verified_thought_ids'])
                        first=job(t.service,receipts[0]['event']['id'],None)
                        self.assertEqual(bool(first['capture_review']['verified_thought_ids']),bool(expected))
                        # Re-delivery is idempotent; no native operation can be inferred from it.
                        repeated=t.capture(rows)['receipts']
                        self.assertEqual([x['event']['id'] for x in repeated],
                                         [x['event']['id'] for x in receipts])
                        self.assertEqual(tuple(t.status()),(wanted,code))
                        from prototypes.assertion_memory.thought_graph import export_graph
                        self.assertEqual(len(export_graph(t.service.thoughts)['nodes']),len(expected))
                        # Existing authorization on the exact job precedes checkpoint lookup.
                        with self.assertRaisesRegex(ValueError,'unknown job or event'):
                            job(t.service,event_id,'different-scope')
                        from prototypes.assertion_memory import database_clear
                        with t.store.transaction(write=True) as db:
                            db.execute('SAVEPOINT known_job_removal')
                            db.execute('DELETE FROM memory_capture_jobs WHERE id=?',(event_id,))
                            self.assertIsNone(db.execute('SELECT job_id FROM memory_source_draft_checkpoints '
                                                        'WHERE job_id=?',(event_id,)).fetchone())
                            db.execute('ROLLBACK TO known_job_removal')
                            db.execute('RELEASE known_job_removal')
                            revision=database_clear.request_revision(db,stage='test')
                            database_clear.clear(db,stage='test',expected_revision=revision)
                            self.assertEqual(db.execute('SELECT count(*) FROM memory_source_draft_checkpoints')
                                               .fetchone()[0],0)

                    else:
                        self.assertNotIn('capture_review',details)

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
