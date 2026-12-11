"""Deterministic provider-free native Main/checker over actual stock machine worker."""
from contextlib import contextmanager,nullcontext
from unittest.mock import patch
import json
from unittest import TestCase

from .capture_batch import run_next
from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_craft_runner import NativeSession,OUTPUT_SCHEMAS
from .native_assertion_check import MAIN_PROPOSAL_SCHEMA
from .processing_provenance import repeat_sources
from .tests import test_capture_batch as stock_fixture
from .tests.test_source_window import Cycle,body,draft


class Peer:
    process=None
    def __init__(self,role,ledger,mode=None):
        self.role,self.ledger,self.mode=role,ledger,mode
        self._notification=lambda _:None
    def begin_turn(self):pass
    def is_open(self):return True
    def _send(self,value):self.tool_response=value
    def call(self,method,params):
        assert method=='turn/start'
        self.params=params
        self.req=json.loads(params['input'][0]['text'])
        self.id=f'frozen-test-{len(self.ledger)}'
        self.ledger.append((self.role,self.req,params['outputSchema']))
        return {'turn':{'id':self.id}}
    def events(self):
        if self.role=='generator':
            req=self.req
            prior=next((row for row in req['comparison'] if row['text']==req['draft']['text']),None)
            options=[row['option'] for row in req['verified_sources']]
            selected=(options[:1] if self.mode in ('incomplete_create','incomplete_yes','incomplete_twice') and not prior
                      and not req.get('repair') else options[-1:]
                      if self.mode=='incomplete_twice' and not prior else list(reversed(options))
                      if self.mode=='reordered_create' and not prior else options)
            result=dict(action='repeat' if prior else 'new',candidate=prior['option'] if prior else None,
                        causes=selected)
            self._notification({'jsonrpc':'2.0','id':'tool-fixture','method':'item/tool/call',
                'params':dict(threadId=self.params['threadId'],turnId=self.id,callId='fixture',
                    namespace=None,tool='frozen_validate',arguments={'proposal':result})})
            mechanical=json.loads(self.tool_response['result']['contentItems'][0]['text'])
            if self.mode in ('incomplete_create','incomplete_yes','incomplete_twice') and len(options)==2 and selected!=options:
                assert mechanical['category'] in ('ready','source_create_incomplete_basis')
            else:
                assert mechanical=={'category':'ready','ready_to_write':True}
            if self.mode=='label_main_rewrite':
                result['question']='A Main turn cannot rewrite a fixed label.'
        else:
            if self.mode=='label_main_rewrite':
                assert not self.req['proposal']['mechanical']['ready_to_write']
                assert self.params['outputSchema']['properties']['verdict']['properties']['decision']['enum']==['no']
            elif self.mode not in ('incomplete_create','incomplete_yes','incomplete_twice'):
                assert self.req['proposal']['mechanical']['ready_to_write'] is True
            label=self.req['proposal'].get('draft',{}).get('question')
            if label is not None:
                assert 'directly answers that exact question' in self.req['instruction']
                assert 'The question is not evidence' in self.req['instruction']
                assert 'question' not in self.params['outputSchema']['properties']
            result={'verdict':{'decision':'yes'}}
            if self.mode in ('incomplete_create','incomplete_yes','incomplete_twice') and not self.req['proposal']['mechanical']['ready_to_write']:
                assert self.req['proposal']['mechanical']['category']=='source_create_incomplete_basis'
                assert self.params['outputSchema']['properties']['verdict']['properties']['decision']['enum']==['no']
                if self.mode in ('incomplete_create','incomplete_twice'):
                    result={'verdict':dict(decision='no',reason='unsupported',hint='Use the entire verified basis.')}
            if self.mode=='label_unsupported':
                assert label=='Who bought the oven?'
                result={'verdict':dict(decision='no',reason='unsupported',hint=None)}
            if self.mode in ('label_no','stale_before_repair'):
                result={'verdict':dict(decision='no',reason='does_not_cover',hint=None)}
            if self.mode=='label_malformed':
                result['question']='A checker cannot rewrite a fixed label.'
        yield 'turn/completed',{'threadId':self.params['threadId'],
            'turn':{'id':self.id,'status':'completed','items':[
            {'id':'final','type':'agentMessage','phase':'final_answer','text':'SENSITIVE_INVALID_JSON_SENTINEL' if self.mode=='main_wire' and self.role=='generator' else json.dumps(result)}]}}


class CheckedStockMainWire(TestCase):
    setUp=stock_fixture.CaptureBatchTest.setUp
    capture=stock_fixture.CaptureBatchTest.capture
    status=stock_fixture.CaptureBatchTest.status

    def exercise(self,*,static=False,phase=None):
        old=self.service.queue.capture_event(self.session,'prior','The water in the kettle boils.',
                    source='urn:fixture:prior',scope='own',actor='fiction-user')
        prior=self.service.thoughts.publish(old.prompt,
            origin={'kind':'source_interpretation','event_id':old.id,'scope':'own','session_id':self.session},
            metadata={'verification':'accepted'},
            bases=[dict(event_id=old.id,span={'start':0,'end':len(old.prompt)},meaning=old.prompt)])
        texts=['The oven heats the loaf.','The water in the kettle boils.']
        multi_basis=phase in ('incomplete_create','incomplete_yes','incomplete_twice','reordered_create')
        if multi_basis:
            texts[0]='The oven heats the loaf. The timer is set to 20 minutes.'
        rows=[r|{'position':i+1,'role':'user','actor_id':'fiction-user','scope':'own','text':texts[i]}
              for i,r in enumerate(self.messages)]
        ids=[r['event']['id'] for r in self.capture(rows)['receipts']]
        ledger=[]
        started=[]
        labels={'label_valid':'Where does the loaf heat?',
                'label_unsupported':'Who bought the oven?',
                'label_no':'Where does the loaf heat?',
                'label_malformed':'Where does the loaf heat?',
                'label_main_rewrite':'Where does the loaf heat?',
                'label_wrong_scope':'Where does the loaf heat?',
                'label_stale':'Where does the loaf heat?'}
        label=labels.get(phase)
        def lane(role):
            if role=='reviewer' and phase=='checker_session':
                raise ConnectionError('SENSITIVE_REVIEWER_OPEN_SENTINEL')
            stats=dict(operations=[],turn_ids={role:[]},tool_results=[])
            return nullcontext(NativeSession(Peer(role,ledger,phase),role,stats,role,external=True))
        @contextmanager
        def runner(event_id):
            started.append(event_id)
            if len(started)==1:
                first=draft(texts[0],*(range(2) if multi_basis else (0,)))
                if label is not None:
                    first['question']=label
                yield Cycle(body(first,draft(texts[1],2 if multi_basis else 1)))
            elif static:
                # Merely having a compatible method or static output is not native authority.
                from types import SimpleNamespace
                with FrozenApplicationCycle(lambda:nullcontext(SimpleNamespace(
                        turn=lambda *_a,**_k:dict(action='new',candidate=None,causes=[0]))),
                        lambda:lane('reviewer')) as bogus:
                    yield bogus
            else:
                with FrozenApplicationCycle(lambda:lane('generator'),lambda:lane('reviewer')) as native:
                    yield native
        from . import native_assertion_check as binding
        from .queue import LeaseLost
        original_lease=binding._assert_repeat_lease
        original_catalog=binding.catalog_from_research
        original_current=binding.current_research_catalog
        current_calls=[]
        def current(*args):
            current_calls.append(None)
            if (phase=='stale_after_checker' and len(current_calls)==2
                    or phase=='stale_before_repair' and len(current_calls)==3):
                return False
            return original_current(*args)
        original_pin=binding._raw_pin
        injected_pin=[]
        def pin(basis):
            result=original_pin(basis)
            if phase=='post_yes_pin' and not injected_pin and ledger and ledger[-1][0]=='reviewer':
                injected_pin.append(None)
                return result+(None,)
            return result
        def lease(*args):
            if phase=='binding_lease' and ledger:
                raise LeaseLost('SENSITIVE_LEASE_SENTINEL')
            return original_lease(*args)
        def catalog(*args,**kwargs):
            if phase=='binding_catalog' and ledger:
                from .model import ModelError
                raise ModelError('SENSITIVE_CATALOG_SENTINEL')
            return original_catalog(*args,**kwargs)
        from .thought_worker import ThoughtWorker
        from dataclasses import replace
        original_process=ThoughtWorker._process_source_claim
        def process(worker,claim,event,context,replay,**options):
            if event.id==ids[0] and phase=='label_wrong_scope':
                event=replace(event,scope='outside')
            if event.id==ids[0] and phase=='label_stale':
                self.service.thoughts.publish('Externally changed inside fixture transaction.',
                    origin=prior.origin,bases=prior.bases,metadata=prior.metadata,
                    thought_id=prior.id,expected_version=prior.version)
            return original_process(worker,claim,event,context,replay,**options)
        with (patch.object(binding,'_assert_repeat_lease',lease),patch.object(binding,'catalog_from_research',catalog),
              patch.object(binding,'_raw_pin',pin),patch.object(binding,'current_research_catalog',current),patch.object(ThoughtWorker,'_process_source_claim',process)):
            self.assertTrue(run_next(self.config,self.store,lambda:False,capture_cycle=runner,
                                    _native_checked_window=True))
        if static:
            self.assertEqual(self.status()[0],'blocked')
            self.assertEqual([self.service.queue.get(e).extracted_ids for e in ids],[[],[]])
            self.assertEqual([t.id for t in self.service.thoughts.list_thoughts()],[prior.id])
            self.assertEqual(ledger,[])
            return
        if phase is not None and phase not in ('label_valid','incomplete_create','reordered_create'):
            code=({'label_no':'batch_checked_main_repair_unchanged',
                   'label_unsupported':'batch_checked_main_repair_unchanged',
                   'label_malformed':'batch_checked_checker_wire_or_verdict',
                   'label_main_rewrite':'batch_source_assertion_plan','incomplete_yes':'batch_source_assertion_plan',
                   'incomplete_twice':'batch_source_assertion_plan','post_yes_pin':'batch_source_assertion_plan',
                   'stale_after_checker':'batch_source_assertion_plan','stale_before_repair':'batch_source_assertion_plan',
                   'label_wrong_scope':'batch_publish_drift_scope_or_material','label_stale':'batch_publish_drift_snapshot_changed'}.get(phase,'batch_checked_'+phase))
            self.assertEqual(tuple(self.status()),('blocked',code))
            self.assertEqual([j.status for j in (self.service.queue.get(e) for e in ids)],['failed','failed'])
            self.assertEqual([self.service.queue.get(e).extracted_ids for e in ids],[[],[]])
            self.assertEqual([t.id for t in self.service.thoughts.list_thoughts()],[prior.id])
            expected=(['generator','reviewer']*2 if phase in ('label_wrong_scope','label_stale','incomplete_twice')
                      else ['generator','reviewer','generator'] if phase in ('label_no','label_unsupported')
                      else ['generator','reviewer'] if label or phase in ('incomplete_yes','post_yes_pin','stale_after_checker','stale_before_repair') else ['generator'])
            self.assertEqual([role for role,_,_ in ledger],expected)
            self.assertEqual(self.service.thoughts.get(prior.id),prior)
            from .storage import MemoryStore
            with MemoryStore(self.db) as reopened,reopened.transaction() as sql:
                self.assertEqual(sql.execute('SELECT error_code FROM memory_capture_batches').fetchone()[0],
                                 code)
                self.assertNotIn('SENSITIVE_',str(sql.execute('SELECT error FROM memory_capture_jobs').fetchall()))
            return
        self.assertEqual(tuple(self.status()),('completed',None))
        jobs=[self.service.queue.get(event) for event in ids]
        self.assertEqual([j.status for j in jobs],['completed','completed'])
        [new]=jobs[0].extracted_ids
        self.assertEqual(jobs[1].extracted_ids,[prior.id])
        saved=self.service.thoughts.get(new)
        self.assertEqual(saved.text,texts[0])
        self.assertEqual(saved.question,label)
        self.assertEqual([b['event_id'] for b in saved.bases],[ids[0]]*(2 if multi_basis else 1))
        if label is not None:
            with self.store.transaction() as sql:
                self.assertEqual(sql.execute('SELECT count(*) FROM memory_thought_reuse_checks WHERE thought_id=?',
                                             (new,)).fetchone()[0],0)
                self.assertEqual(sql.execute('SELECT count(*) FROM memory_thought_aliases').fetchone()[0],0)
            self.assertEqual(ledger[0][1]['draft']['question'],label)
            self.assertEqual(ledger[1][1]['proposal']['draft']['question'],label)
        self.assertEqual(self.service.thoughts.get(prior.id),prior)
        self.assertEqual([b['event_id'] for b in repeat_sources(self.service.thoughts,prior.id)],[ids[1]])
        pairs=3 if phase=='incomplete_create' else 2
        self.assertEqual([r for r,_,_ in ledger],['generator','reviewer']*pairs)
        self.assertEqual([p['operation'] for _,p,_ in ledger],['assertion_choice_proposal','assertion_choice_verdict']*pairs)
        self.assertEqual([p['proposal']['action'] for role,p,_ in ledger if role=='reviewer'],['new']*(pairs-1)+['repeat'])
        if phase=='incomplete_create':
            self.assertEqual(ledger[1][1]['proposal']['mechanical'],
                             {'category':'source_create_incomplete_basis','ready_to_write':False})
            self.assertEqual(ledger[2][1]['repair']['mechanical'],ledger[1][1]['proposal']['mechanical'])
        if multi_basis:
            self.assertEqual([b['meaning'] for b in saved.bases],
                             ['The oven heats the loaf. ','The timer is set to 20 minutes.'])
            self.assertEqual([(b['event_id'],b['span']) for b in saved.bases],
                             [(ids[0],{'start':0,'end':25}),(ids[0],{'start':25,'end':56})])
        self.assertTrue(all(s==MAIN_PROPOSAL_SCHEMA for role,_,s in ledger if role=='generator'))
        self.assertNotIn('assertion_choice_proposal',OUTPUT_SCHEMAS)
        self.assertEqual(len(self.service.thoughts.list_thoughts()),2)
        self.assertFalse(run_next(self.config,self.store,lambda:False,capture_cycle=runner,
                                 _native_checked_window=True))


    def check_terminal_diagnostic(self, phase, code, step):
        import json
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',
                             level='WARNING') as logs:
            self.exercise(phase=phase)
        self.assertEqual(len(logs.records),1)
        result=json.loads(logs.records[0].getMessage().split(': ',1)[1])
        self.assertEqual(set(result),{'id','batch','slot','route','admission','step','terminal','code','checker_category','checks'})
        self.assertEqual((result['terminal'],result['code'],result['route'],result['admission'],
                          result['slot'],result['step']),
                         ('blocked',code,'native_checked','checked',0,step))
        self.assertRegex(result['id'],r'^[a-f0-9]{32}$')
        return result

    def test_same_generic_failure_can_mean_two_mechanically_invalid_nos(self):
        r=self.check_terminal_diagnostic('incomplete_twice','batch_source_assertion_plan','native_missing_approval')
        self.assertEqual(r['checks'],[dict(action='new',mechanical='source_create_incomplete_basis',
            outcome='no',disposition='checker_no')]*2)

    def test_same_generic_failure_can_mean_yes_then_pin_fence(self):
        r=self.check_terminal_diagnostic('post_yes_pin','batch_source_assertion_plan','native_missing_approval')
        self.assertEqual(r['checks'],[dict(action='new',mechanical='ready',
            outcome='yes',disposition='basis_mismatch_after_yes')])

    def test_discarded_wire_result_and_catalog_drift_before_repair_are_distinct(self):
        r=self.check_terminal_diagnostic('stale_after_checker','batch_source_assertion_plan','native_checker_snapshot')
        self.assertEqual(r['checks'],[dict(action='new',mechanical='ready',
            outcome='stale_after',disposition=None)])

    def test_catalog_drift_records_first_no_without_second_call(self):
        r=self.check_terminal_diagnostic('stale_before_repair','batch_source_assertion_plan','native_missing_approval')
        self.assertEqual(r['checks'],[dict(action='new',mechanical='ready',
            outcome='no',disposition='catalog_changed_before_repair')])

    def test_attempt_distinguishes_native_checker_envelope(self):
        self.check_terminal_diagnostic('label_malformed','batch_checked_checker_wire_or_verdict',
                                       'native_checker_envelope')

    def test_attempt_correlates_generic_code_with_mechanical_contract_reason(self):
        import json
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',
                             level='WARNING') as logs:
            self.exercise(phase='label_main_rewrite')
        record=json.loads(logs.records[0].getMessage().split(': ',1)[1])
        self.assertEqual((record['code'],record['step'],record['checker_category']),
                        ('batch_source_assertion_plan','native_checker_envelope',
                         'yes_mechanically_disallowed'))

    def test_attempt_distinguishes_native_unchanged_repair(self):
        self.check_terminal_diagnostic('label_no','batch_checked_main_repair_unchanged',
                                       'native_repair_unchanged')

    def test_incomplete_create_basis_is_returned_to_main_before_publish(self):
        self.exercise(phase='incomplete_create')

    def test_incomplete_create_basis_rejects_false_yes_without_publication(self):
        self.check_terminal_diagnostic('incomplete_yes','batch_source_assertion_plan','native_checker_envelope')

    def test_reordered_same_basis_publishes_original_verified_order(self):
        self.exercise(phase='reordered_create')

    def test_create_mechanical_requires_exact_unique_source_pins(self):
        from .native_assertion_check import ClosedCatalog,project_assertion_check
        raw='One. Two.'
        make=lambda sources:ClosedCatalog([],sources,exact_read_snapshot='a'*64)
        verified={'text':'Two stated facts.'}
        cat=make([(0,'source',raw,0,5),(1,'source',raw,5,9)])
        diagnose=lambda c,opts:project_assertion_check(c,
            dict(action='new',candidate=None,causes=opts),verified)['mechanical']
        self.assertEqual(diagnose(cat,[1,0]),{'ready_to_write':True,'category':'ready'})
        self.assertEqual(diagnose(cat,[1])['category'],'source_create_incomplete_basis')
        self.assertFalse(diagnose(cat,[0,1,99])['ready_to_write'])
        self.assertFalse(diagnose(cat,[0,1,1])['ready_to_write'])
        duplicate=make([(0,'source',raw,0,5),(1,'source',raw,0,5)])
        self.assertEqual(diagnose(duplicate,[0,1])['category'],'source_create_incomplete_basis')

    def test_stock_main_then_independent_checker_then_atomic_new_and_repeat(self):
        self.exercise()

    def test_static_non_native_result_cannot_enter_checked_machine_worker(self):
        self.exercise(static=True)


    def test_real_nonmember_stock_lease_cannot_impersonate_machine_batch(self):
        from .model import ModelError
        from .native_assertion_check import native_checked_window_slot
        from .thought_processing import TracedThoughtWorker
        queue=self.service.queue
        event=queue.capture_event(self.session,'independent','Independent source.',
                                  source='urn:fixture:standalone',scope='own',actor='recipient')
        def must_not_open(_):
            raise AssertionError('scope failure must precede any native turn')
        worker=TracedThoughtWorker(queue,self.service.engine,
                    processing_session_ids=(self.session,),capture_cycle=must_not_open)
        claim=worker._claim_source(event_id=event.id)
        self.assertIsNotNone(claim)
        worker.capture_batch_id=self.batch_id
        raw=dict(event_id=event.id,span={'start':0,'end':len(event.prompt)},meaning=event.prompt)
        # Initialize the existing stock batch tables, without admitting this source to them.
        self.capture()
        with self.assertRaisesRegex(ModelError,'member is not owned'):
            native_checked_window_slot(worker,event,[({'text':event.prompt,'question':None},[raw])],claim)


    def test_closed_terminal_main_decode_failure_after_completed_native_turn(self):
        self.exercise(phase='main_wire')

    def test_closed_terminal_checker_session_failure_after_valid_main(self):
        self.exercise(phase='checker_session')


    def test_diagnostic_phase_leaves_exact_native_exception_type_and_identity(self):
        from .model import ModelProviderUnavailable
        from .native_assertion_check import _checked_phase,checked_window_failure_phase
        error=ModelProviderUnavailable.__new__(ModelProviderUnavailable)
        with self.assertRaises(ModelProviderUnavailable) as captured:
            with _checked_phase('post_main_binding'),_checked_phase('checker_session'):
                raise error
        self.assertIs(captured.exception,error)
        self.assertEqual(checked_window_failure_phase(error),'checker_session')


    def test_fixed_source_question_gets_explicit_checker_review_and_no_alias(self):
        self.exercise(phase='label_valid')

    def test_unsupported_fixed_source_question_rolls_back(self):
        self.exercise(phase='label_unsupported')

    def test_explicit_checker_no_for_fixed_source_question_rolls_back(self):
        self.exercise(phase='label_no')

    def test_checker_malformed_attempt_to_rewrite_fixed_source_question_rolls_back(self):
        self.exercise(phase='label_malformed')

    def test_post_main_binding_revoked_lease_has_exact_safe_code(self):
        self.exercise(phase='binding_lease')

    def test_post_main_binding_catalog_rejection_has_exact_safe_code(self):
        self.exercise(phase='binding_catalog')


    def test_main_attempt_to_rewrite_fixed_question_is_no_only_and_cannot_commit(self):
        self.exercise(phase='label_main_rewrite')

    def test_labeled_create_wrong_scope_blocks_stock_batch(self):
        self.exercise(phase='label_wrong_scope')

    def test_labeled_create_stale_prior_rolls_back_stock_batch(self):
        self.exercise(phase='label_stale')


class BatchVerdictPeer(Peer):
    def events(self):
        r=self.req
        if self.mode=='no_terminal' and self.role=='reviewer':
            return
        if self.role=='generator' and r['draft']['text']==FOCUS:
            old=next(x for x in r['comparison'] if x['text']==r['draft']['text'])
            causes=[x['option'] for x in r['verified_sources']]
            result=dict(action='new',candidate=None,causes=causes) if 'repair' in r else dict(action='repeat',candidate=old['option'],causes=causes)
            if 'repair' in r:assert r['repair']['reason']=='unresolved'
        elif self.role=='reviewer' and self.mode=='no' and (r['proposal']['action']=='repeat' or r['proposal'].get('draft',{}).get('text')==FOCUS):
            assert r['proposal']['mechanical']['ready_to_write']
            result={'verdict':dict(decision='no',reason='unresolved',hint='Review the selected, grounded choice.')}
        else:
            yield from super().events()
            return
        yield 'turn/completed',{'threadId':self.params['threadId'],
           'turn':{'id':self.id,'status':'completed','items':[{'id':'final','type':'agentMessage','phase':'final_answer','text':json.dumps(result)}]}}

FOCUS='The cabinet holds the service checklist.'
TEXTS=('The workshop lamp uses a 7-watt bulb.',FOCUS,'The workshop pump runs on twelve volts.','The workshop has four labeled drawers.')

class FourSourceVerdictCase(TestCase):
    def exercise(self,mode):
        f=stock_fixture.CaptureBatchTest();f.setUp()
        self.addCleanup(f.doCleanups)
        raw=f.service.queue.capture_event(f.session,'preexisting-prior',FOCUS,source='fixture://prior',
                              scope='own',actor='fiction-A')
        prior=f.service.thoughts.publish(FOCUS,
             origin={'kind':'source_interpretation','event_id':raw.id,'scope':'own','session_id':f.session},
             metadata={'verification':'accepted'},bases=[dict(event_id=raw.id,span={'start':0,'end':len(FOCUS)},meaning=FOCUS)])
        def msg(i,text):
            return dict(session_id=f.session,message_id='fixture-'+str(i),actor_id=('fiction-A','fiction-B')[i%2],
                scope='own',role='user',position=i,text=text,source='fixture://batch/'+str(i),
                delivery={k:f.stream[k] for k in ('stream_id','epoch')}|{'seq':i+1})
        ids=[r['event']['id'] for r in f.capture([msg(i,text) for i,text in enumerate(TEXTS)])['receipts']]
        calls=[]
        opened=[]
        def lane(role):
            stats=dict(operations=[],turn_ids={role:[]},tool_results=[])
            return nullcontext(NativeSession(BatchVerdictPeer(role,calls,mode),role,stats,role,external=True))
        @contextmanager
        def cycle(event_id):
            opened.append(event_id)
            if len(opened)==1:yield Cycle(body(*(draft(t,i) for i,t in enumerate(TEXTS))))
            else:
                with FrozenApplicationCycle(lambda:lane('generator'),lambda:lane('reviewer')) as native:yield native
        self.assertTrue(run_next(f.config,f.store,lambda:False,capture_cycle=cycle,_native_checked_window=True))
        jobs=[f.service.queue.get(e).status for e in ids]
        self.assertEqual(f.service.thoughts.get(prior.id),prior)
        if mode in ('no','no_terminal'):
            from .storage import MemoryStore
            with MemoryStore(f.db) as reopen,reopen.transaction() as db:
                self.assertEqual(tuple(db.execute('select state,error_code from memory_capture_batches').fetchone()),
                                 tuple(f.status()))
                self.assertEqual(db.execute('select count(*) from memory_ingest_receipts').fetchone()[0],4)
                self.assertEqual(db.execute('select count(*) from memory_thought_versions').fetchone()[0],1)
                self.assertEqual(db.execute("select count(*) from memory_capture_jobs where error like '%synthetic private%'").fetchone()[0],0)
        if mode=='no':
            self.assertEqual(tuple(f.status()),('blocked','batch_semantic_no_unresolved_unresolved'))
            self.assertEqual(jobs,['failed']*4)
            self.assertEqual(len(f.service.thoughts.list_thoughts()),1)
            self.assertEqual([r for r,_,_ in calls],['generator','reviewer']*3)
        elif mode=='no_terminal':
            self.assertEqual(tuple(f.status()),('blocked','provider_outcome_unknown'))
            self.assertEqual(jobs,['failed']*4)
            self.assertEqual(len(f.service.thoughts.list_thoughts()),1)
            self.assertEqual([r for r,_,_ in calls],['generator','reviewer'])
        else:
            self.assertEqual(tuple(f.status()),('completed',None))
            self.assertEqual(jobs,['completed']*4)
            self.assertEqual(len(f.service.thoughts.list_thoughts()),4)
            self.assertEqual([r['event_id'] for r in repeat_sources(f.service.thoughts,prior.id)],[ids[1]])

    def test_control_yes(self):self.exercise('yes')
    def test_independent_double_no(self):self.exercise('no')
    def test_checker_ack_without_terminal_is_not_semantic_no_or_recoverable(self):
        import json
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',
                             level='WARNING') as logs:
            self.exercise('no_terminal')
        self.assertEqual(len(logs.records),1)
        result=json.loads(logs.records[0].getMessage().split(': ',1)[1])
        self.assertEqual((result['terminal'],result['code'],result['route'],result['step']),
                         ('blocked','provider_outcome_unknown','native_checked','wire_ack_without_terminal'))
        self.assertEqual(result['checks'][-1],dict(action='new',mechanical='ready',
            outcome=None,disposition=None))
        self.assertNotIn('synthetic private',logs.records[0].getMessage())

class DraftRevisionStockWire(TestCase):
    setUp=stock_fixture.CaptureBatchTest.setUp
    capture=stock_fixture.CaptureBatchTest.capture
    status=stock_fixture.CaptureBatchTest.status
    original='The temperature reading was exact.'
    corrected='The temperature reading was an estimate.'
    previous='The operator checked the instrument.'

    def run_case(self,mode):
        owner=self
        fixed_label='How precise was the temperature reading?' if mode=='fixed_label' else None
        ledger=[]
        old_turn=[]
        text1='The operator checked the instrument.'
        text2='The temperature reading was an estimate.'
        rows=[r|{'position':i,'role':'user','actor_id':'fiction-user','scope':'own','text':text}
              for i,(r,text) in enumerate(zip(self.messages,(text1,text2)))]
        ids=[r['event']['id'] for r in self.capture(rows)['receipts']]
        cycles=[]
        class DraftPeer(Peer):
            def events(self):
                op=self.req['operation']
                returned_id=self.id
                if op=='assertion_choice_proposal':
                    assert not self.req['comparison']
                    # Red control models the observed old structural dead-end: when
                    # asked to repair only the choice, it invalidates the handles.
                    empty=(self.req.get('repair') or mode=='empty_attempt_if_redundant'
                           and self.req['draft']['text']==owner.original)
                    result=dict(action='new',candidate=None,causes=[] if empty else
                                [r['option'] for r in self.req['verified_sources']])
                elif op=='assertion_choice_verdict':
                    text=self.req['proposal']['draft']['text']
                    mechanical=self.req['proposal']['mechanical']
                    if text==owner.original:
                        old_turn.append(self.id)
                    elif mode=='wrong_checker_turn' and text==owner.corrected:
                        returned_id=old_turn[0]  # stale approval bound to initial draft's wire turn
                    deny=(not mechanical['ready_to_write'] or text==owner.original
                          or mode=='second_no' and text==owner.corrected)
                    result={'verdict':dict(decision='no',reason='unsupported',hint='Keep only what the source supports.')
                            if deny else dict(decision='yes')}
                elif op=='construct':
                    feedback=self.req['source_revision']
                    assert feedback=={'previous':{'text':owner.original,'question':fixed_label},
                                      'checker':{'reason':'unsupported','hint':'Keep only what the source supports.'}}
                    records=next(iter(self.req['snapshot']['slots'].values()))
                    assert [x['role'] for x in records]==['context','source']
                    assert [x['fragments'][0]['text'] for x in records]==[text1,text2]
                    sibling,target=(x['fragments'][0]['option'] for x in records)
                    output={
                        'unchanged':draft(owner.original,target),
                        'weak_format':draft(owner.original.upper(),target),
                        'unrelated':draft('The refrigerator is new.',target),
                        'bad_question':draft(owner.corrected,target)|{'question':'How exact was the temperature?'},
                        'unsupported_option':draft(owner.corrected,999),
                        'foreign_origin':draft(owner.corrected,sibling),
                    }.get(mode,draft(owner.corrected,target)|{'question':fixed_label})
                    result=body(output) if mode!='empty' else body()
                elif op=='verify':
                    slots=[slot for slot,_ in self.req['offered']]
                    if mode=='unrelated':
                        result={'accepted':[],'objections':[{'slot':slots[0],'option':self.req['offered'][0][1]['support_fragments'][0],
                            'reason':'unsupported_claim','repair_hint':'Remove unsupported statement.'}]}
                    else:
                        result={'accepted':slots,'objections':[]}
                elif op=='source_coverage':
                    result={'omissions':[{'option':self.req['primary_options'][0],'hint':'Preserve the grounded qualification.'}]} if mode=='coverage_gap' else {'omissions':[]}
                elif op=='repair_structure' and mode in ('unsupported_option','foreign_origin'):
                    result=self.req['rejected_body']
                elif op=='repair' and mode=='unrelated':
                    result={str(x['slot']):draft('The refrigerator is new.',x['option'])
                            for x in self.req['objections']}
                elif op=='source_coverage_repair' and mode=='coverage_gap':
                    result=body(draft('The operator checked the equipment.',self.req['omissions'][0]['option']))
                else:
                    raise AssertionError(op)
                yield 'turn/completed',{'threadId':self.params['threadId'],'turn':{'id':returned_id,'status':'completed',
                    'items':[{'id':'final','type':'agentMessage','phase':'final_answer','text':json.dumps(result)}]}}
        def lane(role):
            stats=dict(operations=[],turn_ids={role:[]},tool_results=[])
            return nullcontext(NativeSession(DraftPeer(role,ledger),role,stats,role,external=True))
        @contextmanager
        def runner(event_id):
            cycles.append(event_id)
            if len(cycles)==1:
                yield Cycle(body(draft(self.previous,0),draft(self.original,1)|{'question':fixed_label}))
            else:
                with FrozenApplicationCycle(lambda:lane('generator'),lambda:lane('reviewer')) as cycle:
                    yield cycle
        from .queue import LeaseLost
        original_lease=type(self.service.queue)._assert_owned
        def owned(queue,db,claim):
            if mode=='lease_lost' and any(p['operation']=='assertion_choice_verdict' and
                    p['proposal']['draft']['text']==self.original for _,p,_ in ledger):
                raise LeaseLost('synthetic lease lost before revision dispatch')
            return original_lease(queue,db,claim)
        from . import native_assertion_check as binding
        original_current=binding.current_research_catalog
        original_review=binding.review_claimed_create
        stale=[]
        def reviewed(cycle,envelope,research,proposal,queue,claim,**kwargs):
            text=research.assertion[0]['text']
            if mode=='stale_approval_material' and text==self.original:
                stale.append((envelope,binding.catalog_from_research(research,envelope)))
            approval=original_review(cycle,envelope,research,proposal,queue,claim,**kwargs)
            if mode=='stale_approval_material' and text==self.corrected:
                from dataclasses import replace
                assert approval is not None and len(stale)==1
                assert stale[0][0].digest!=approval.envelope.digest
                assert stale[0][1]._read_snapshot!=approval.catalog._read_snapshot
                # Simulate a stale same-owner approval binding: current claim,
                # revised materials, but exact sealed old envelope and catalog.
                return replace(approval,envelope=stale[0][0],catalog=stale[0][1])
            return approval
        def current(*args,**kwargs):
            if mode=='stale_revised_snapshot' and ledger and ledger[-1][1]['operation']=='assertion_choice_verdict':
                if ledger[-1][1]['proposal']['draft']['text']==self.corrected:
                    return False
            return original_current(*args,**kwargs)
        with (patch.object(type(self.service.queue),'_assert_owned',owned),
              patch.object(binding,'current_research_catalog',current),
              patch.object(binding,'review_claimed_create',reviewed)):
            self.assertTrue(run_next(self.config,self.store,lambda:False,capture_cycle=runner,
                                     _native_checked_window=True))
        outcomes=[self.service.queue.get(e) for e in ids]
        from .storage import MemoryStore
        with MemoryStore(self.db) as reopened,reopened.transaction() as sql:
            self.assertEqual(sql.execute('SELECT count(*) FROM memory_ingest_receipts').fetchone()[0],2)
            self.assertEqual(sql.execute('SELECT count(*) FROM memory_raw_events').fetchone()[0],2)
            version_count=sql.execute('SELECT count(*) FROM memory_thought_versions').fetchone()[0]
        revisions=[p for _,p,_ in ledger if p['operation']=='construct']
        self.assertEqual(len(revisions),0 if mode=='lease_lost' else 1)
        if mode in ('green','fixed_label','empty_attempt_if_redundant'):
            self.assertEqual(tuple(self.status()),('completed',None))
            self.assertEqual([j.status for j in outcomes],['completed']*2)
            self.assertEqual(version_count,2)
            actual={t.text:[b['event_id'] for b in t.bases] for t in self.service.thoughts.list_thoughts()}
            self.assertEqual(actual,{self.previous:[ids[0]],self.corrected:[ids[1]]})
            for thought in self.service.thoughts.list_thoughts():
                target=0 if thought.text==self.previous else 1
                self.assertEqual(thought.origin['event_id'],ids[target])
                raw=(text1,text2)[target]
                self.assertEqual([(b['event_id'],b['span'],b['meaning']) for b in thought.bases],
                                 [(ids[target],{'start':0,'end':len(raw)},raw)])
            self.assertEqual(next(t.question for t in self.service.thoughts.list_thoughts() if t.text==self.corrected),fixed_label)
            packets=[p['proposal'] for _,p,_ in ledger if p['operation']=='assertion_choice_verdict']
            self.assertEqual([p['draft']['text'] for p in packets],[self.previous,self.original,self.corrected])
            self.assertEqual(packets[1]['causes'],packets[2]['causes'])
            self.assertNotEqual(packets[1]['snapshot'],packets[2]['snapshot'])
            operations=[p['operation'] for _,p,_ in ledger]
            self.assertIn('verify',operations)
            self.assertIn('source_coverage',operations)
            self.assertNotIn('assertion_choice_proposal',operations)
        else:
            self.assertEqual(self.status()[0],'blocked')
            if mode=='stale_approval_material':
                self.assertEqual(self.status()[1],'batch_publish_drift_snapshot_changed')
            if mode in ('unsupported_option','foreign_origin','unrelated','coverage_gap'):
                self.assertNotEqual(self.status()[1],'provider_outcome_unknown')
            self.assertEqual([j.status for j in outcomes],['failed']*2)
            self.assertEqual(version_count,0)
            self.assertEqual([j.extracted_ids for j in outcomes],[[],[]])
    def test_ready_initial_no_then_meaningfully_revised_and_independently_checked(self):self.run_case('green')
    def test_unchanged_revision_cannot_be_resubmitted(self):self.run_case('unchanged')
    def test_regeneration_cannot_turn_rejection_into_empty_success(self):self.run_case('empty')
    def test_unsupported_replacement_cannot_fall_through(self):self.run_case('unrelated')
    def test_wrong_evidence_handle_rolls_back_original_slots(self):self.run_case('unsupported_option')
    def test_context_source_cannot_become_primary_owner(self):self.run_case('foreign_origin')
    def test_new_question_does_not_replace_frozen_label(self):self.run_case('bad_question')
    def test_lease_loss_blocks_revision_with_no_model_call(self):self.run_case('lease_lost')
    def test_second_semantic_no_is_terminal_not_recursive(self):self.run_case('second_no')
    def test_format_only_revisions_are_not_new_material(self):self.run_case('weak_format')
    def test_coverage_gap_does_not_disappear(self):self.run_case('coverage_gap')
    def test_existing_fixed_question_remains_bound_through_revision(self):self.run_case('fixed_label')
    def test_stale_wire_yes_cannot_authorize_revised_draft(self):self.run_case('wrong_checker_turn')
    def test_changed_revised_catalog_rejects_yes_after_completion(self):self.run_case('stale_revised_snapshot')
    def test_stale_sealed_approval_material_cannot_publish_revised_claim(self):self.run_case('stale_approval_material')
    def test_fixed_no_prior_pins_avoid_redundant_empty_action_seam(self):self.run_case('empty_attempt_if_redundant')
