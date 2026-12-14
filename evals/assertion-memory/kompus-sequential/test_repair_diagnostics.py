import json
import sqlite3
import unittest
from repair_diagnostics import classify, summary

class RepairDiagnosticTests(unittest.TestCase):
    def test_static_candidate_meaning_reasons_all_distinct(self):
        expected={
            'invalid planned thought meaning':'meaning_plan_item_shape',
            'invalid bounded thought meaning text':'meaning_plan_item_text',
            'invalid ordinary subject meaning':'subject_meaning_invalid',
            'thought relation meaning must contain semantic text':'relation_meaning_invalid',
            'thought missing source meaning must contain semantic text':'missing_source_meaning_text',
        }
        self.assertEqual({k:classify(k) for k in expected},expected)
        self.assertEqual(len(set(expected.values())),len(expected))
        self.assertEqual(classify('subject_meaning_invalid'),'subject_meaning_invalid')

    def test_arbitrary_values_are_not_exposed_even_with_valid_prefix(self):
        for reason in ('invalid ordinary subject meaning: owner@example.invalid',
                       'thought relation meaning must contain semantic text\nSecrets',
                       {'redacted':True}):
            self.assertEqual(classify(reason),'unclassified_static_reason')
            self.assertEqual(classify(reason,True),'redacted')

    def test_committed_failed_run_receipt_is_read_only_and_minimized(self):
        with sqlite3.connect(':memory:') as db:
            db.executescript('CREATE TABLE memory_thought_runs(id,operation);'
                'CREATE TABLE memory_thought_trace_events(run_id,stage,data);')
            db.execute('INSERT INTO memory_thought_runs VALUES (?,?)',('raw-secret-run','consolidate'))
            for n,reason in enumerate(('invalid ordinary subject meaning',
                                       'thought relation meaning must contain semantic text'),1):
                db.execute('INSERT INTO memory_thought_trace_events VALUES (?,?,?)',
                    ('raw-secret-run','model_contract_repair',json.dumps({'details':{
                        'task':'Find useful shared thought question','attempt':n,'reason':reason,
                        'request_payload':'private prompt for owner@example.invalid'}})))
            db.commit()
            db.execute('PRAGMA query_only=ON')
            receipt=summary(db)
            self.assertEqual({r['reason'] for r in receipt['repairs']},
                             {'subject_meaning_invalid','relation_meaning_invalid'})
            emitted=json.dumps(receipt)
            for forbidden in ('raw-secret-run','owner@example.invalid','request_payload'):
                self.assertNotIn(forbidden,emitted)
