import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from prototypes.assertion_memory import serial_app_server_audit as audit
from prototypes.assertion_memory.diagnostic_privacy import diagnostic_scope


class SerialAuditTest(unittest.TestCase):
    session = 'kompus-serial-fixture'

    def test_resolves_source_and_automatic_question_but_not_manual_or_other_session(self):
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE memory_raw_events(id,session_id,actor,source)')
            db.execute('CREATE TABLE memory_interactive_queries(id,arguments)')
            db.execute('INSERT INTO memory_raw_events VALUES(?,?,?,?)',
                       ('replica',self.session,'synthetic-eval-user','urn:craft:test:'+self.session+':01'))
            db.execute('INSERT INTO memory_interactive_queries VALUES(?,?)',
                       ('auto',json.dumps({'source_event_id':'replica'})))
            db.execute('INSERT INTO memory_interactive_queries VALUES(?,?)',('manual','{}'))
            self.assertEqual(audit.audited_source(db,'replica',self.session),'replica')
            self.assertEqual(audit.audited_source(db,'auto',self.session),'replica')
            self.assertIsNone(audit.audited_source(db,'manual',self.session))
            self.assertIsNone(audit.audited_source(db,'auto','kompus-serial-other'))

    def test_visible_structure_and_tool_output_not_mutated_or_retained_when_tainted(self):
        with TemporaryDirectory() as tmp:
            directory=Path(tmp)/'audit'
            packet=audit.Audit(directory,self.session,'fixture','question-job')
            row=SimpleNamespace(stats={'serial_audit':packet},role='generator')

            @audit.record_serial_turn
            def turn(_, request, *, tools, dispatch):
                dispatch({'method':'tools/call','params':{'action':'search'}})
                return {'thoughts':['original']}

            input_data={'operation':'research','question':'Что такое Компус?','secret':'dont-record'}
            output=turn(row,input_data,tools=(),dispatch=lambda _: {'result':'allowed result'})
            input_data['question']='modified'
            output['thoughts'].append('modified')
            with diagnostic_scope() as state:
                state.restricted=True
                packet.save()
                self.assertFalse(directory.exists())
            packet.save()
            saved=json.loads(next(directory.glob('*.json')).read_text())
            entry=saved['turns'][0]
            self.assertEqual(entry['input']['question'],'Что такое Компус?')
            self.assertEqual(entry['input']['secret'],'[redacted]')
            self.assertEqual(entry['output']['thoughts'],['original'])
            self.assertEqual(entry['tools'],[{'input':{'action':'search'},'output':{'result':'allowed result'}}])
