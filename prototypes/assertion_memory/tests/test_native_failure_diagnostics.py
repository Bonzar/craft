"""Process stock Session notifications without inspecting provider text."""
from io import BytesIO
from types import SimpleNamespace
import json
import unittest

from ..frozen_craft_runner import NativeSession, collect_transport_trace
from ..native_failure_diagnostics import native_failure_log_record, stock_transport_log_record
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
        sessions=[]
        for thread,role,operation,category in [('first','generator','construct','unauthorized'),
                                               ('second','generator','construct','sandboxError')]:
            wire=Wire(thread,category)
            session=NativeSession(wire,thread,stats,role)
            sessions.append(session)
            with self.assertRaises(RepairProviderUncertain):
                session.turn(
                    {'operation':operation},tools=(),dispatch=lambda _:self.fail('unexpected tool'))
        record=native_failure_log_record(stats['first_native_failure'])
        self.assertEqual((record['role'],record['operation'],record['terminal']['category']),
                         ('generator','construct','unauthorized'))
        self.assertNotIn('private',json.dumps(record))
        self.assertNotIn('stock_transport',stats['first_native_failure'])
        sessions[1].finish_transport_trace([])
        self.assertNotIn('stock_transport',stats['first_native_failure'])
        sessions[0].finish_transport_trace(None)
        self.assertEqual(stock_transport_log_record(stats['first_native_failure']['stock_transport'])['state'],
                         'unknown')

    def test_stock_stderr_projection_no_raw_text_and_distinguishes_empty(self):
        def frame(event,**data):
            return {'target':'codex_otel.trace_safe','level':'INFO',
                    'fields':{'event.name':event,'private':'sensitive body',**data}}
        frames=[
            frame('codex.websocket_connect', **{'http.response.status_code':101}),
            frame('codex.websocket_request',success='true'),
            frame('codex.api_request',endpoint='/responses',**{'http.response.status_code':503}),
            frame('codex.startup_phase',**{'startup.phase':'startup_prewarm_total','startup.status':'failed'}),
            frame('codex.api_request',endpoint='private_url',**{'http.response.status_code':200}),
            frame('codex.api_request',endpoint='/responses',**{'http.response.status_code':'private'}),
        ]
        counts,state={},{}
        collect_transport_trace(BytesIO(''.join(json.dumps(x)+'\n' for x in frames).encode()),counts,state)
        self.assertEqual(state,{'drained':True})
        rows=[dict(stage=s,transport=t,statusType=k,status=v,count=n) for (s,t,k,v),n in counts.items()]
        rows.append({'stage':'request','transport':'http','statusType':'http_status','status':'private','count':1})
        result=stock_transport_log_record(rows)
        self.assertEqual(result['scope'],'failed_session')
        self.assertEqual(result['state'],'observed')
        self.assertEqual([v['status'] for v in result['counts']],[101,'sent',503,'failed',None])
        self.assertNotIn('private',json.dumps(result))
        self.assertEqual(stock_transport_log_record([])['state'],'no_counter')
        self.assertEqual(stock_transport_log_record(None)['state'],'unknown')
        self.assertEqual(stock_transport_log_record(rows*40)['state'],'truncated')
        broken=BytesIO()
        broken.close()
        state={}
        collect_transport_trace(broken,{},state)
        self.assertEqual(state,{})
