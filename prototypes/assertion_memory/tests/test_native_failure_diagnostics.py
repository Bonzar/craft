"""Process stock Session notifications without inspecting provider text."""
from types import SimpleNamespace
import json
import unittest

from ..frozen_craft_runner import NativeSession
from ..native_failure_diagnostics import native_failure_log_record
from ..turn_source.capture_repair import RepairProviderUncertain, Session


class NativeFailureDiagnosticsTest(unittest.TestCase):
    def failure(self, error, *, events=(), state='failed'):
        process = SimpleNamespace(poll=lambda:None)

        class Wire:
            def __init__(self):
                self.process=process

            def call(self, method, params):
                assert method=='turn/start'
                return {'turn':{'id':'turn'}}

            def events(self):
                yield from events
                yield 'turn/completed', {'threadId':'thread','turn':{
                    'id':'turn','status':state,'items':[],'error':error}}

        session = Session(Wire(),None,())
        session.thread_id='thread'
        session.process=process
        observation,counters={},{}
        with self.assertRaises(RepairProviderUncertain):
            session.turn({'operation':'construct'},{},error_counts=counters,
                         transport_observation=observation)
        return native_failure_log_record({'role':'generator','operation':'construct',
            'stage':'native_turn','reason':'provider_turn_failed',
            'observation':observation,'counters':counters,
            'url':'private URL', 'raw':'private body'})

    def test_matching_terminal_status_and_typed_transport_context(self):
        fake_retry={'threadId':'thread','turnId':'turn','willRetry':True,
                    'error':{'codexErrorInfo':{'responseStreamDisconnected':{}},
                             'additionalDetails':'request timed out','message':'private'}}
        rec=self.failure({'codexErrorInfo':{'httpConnectionFailed':{'httpStatusCode':503}},
                          'message':'private payload'},events=[
            ('error',{**fake_retry,'turnId':'foreign'}),
            ('error',fake_retry),
            ('warning',{'threadId':'thread','message':
                        'Falling back from WebSockets to HTTPS transport. private url'}),
        ])
        self.assertEqual(rec['terminal'],
                         {'status':'failed','category':'httpConnectionFailed','http_status':503})
        self.assertEqual(rec['matched_turn_errors'],[{
            'category':'responseStreamDisconnected','http_status':None,'will_retry':True,
            'count':1,'detail':'request_timeout'}])
        self.assertEqual(rec['thread_window_ws_to_https'],'observed')
        self.assertNotIn('private',json.dumps(rec))

    def test_malformed_secret_fields_missing_error_and_foreign_fallback(self):
        foreign=('warning',{'threadId':'foreign','message':
                            'Falling back from WebSockets to HTTPS transport. private'})
        for error in (None,{'codexErrorInfo':'private token'}, {'codexErrorInfo':{'private':543}}):
            rec=self.failure(error,events=[foreign])
            self.assertEqual(rec['terminal'],{'status':'failed','category':'unknown','http_status':None})
            self.assertEqual(rec['thread_window_ws_to_https'],'unknown')
            self.assertNotIn('private', json.dumps(rec))
        for malformed in ('private',True,1,900):
            rec=self.failure({'codexErrorInfo':{'httpConnectionFailed':{'httpStatusCode':malformed}}})
            self.assertEqual(rec['terminal']['category'],'httpConnectionFailed')
            self.assertIsNone(rec['terminal']['http_status'])

    def test_native_session_keeps_first_matching_cause_and_isolates_roles(self):
        process=SimpleNamespace(poll=lambda:None)
        class Wire:
            def __init__(self,thread,category):
                self.thread,self.category,self.process=thread,category,process
                self._notification=lambda _:None
            def call(self,method,_):
                assert method=='turn/start'
                return {'turn':{'id':'turn'}}
            def events(self):
                yield 'turn/completed',{'threadId':self.thread,'turn':{
                    'id':'turn','status':'failed','error':{'codexErrorInfo':self.category,
                                                          'message':'private request body'}}}
        stats={'turn_ids':{'first':[],'second':[]},'operations':[],'tool_results':[]}
        for thread,role,operation,category in [('first','generator','construct','unauthorized'),
                                               ('second','reviewer','verify','sandboxError')]:
            wire=Wire(thread,category)
            with self.assertRaises(RepairProviderUncertain):
                NativeSession(wire,thread,stats,role).turn(
                    {'operation':operation},tools=(),dispatch=lambda _:self.fail('unexpected tool'))
        record=native_failure_log_record(stats['first_native_failure'])
        self.assertEqual((record['role'],record['operation'],record['terminal']['category']),
                         ('generator','construct','unauthorized'))
        self.assertNotIn('private',json.dumps(record))
