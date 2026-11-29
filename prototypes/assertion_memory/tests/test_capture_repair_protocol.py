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
