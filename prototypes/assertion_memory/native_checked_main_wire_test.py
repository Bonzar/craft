"""Deterministic provider-free native Main/checker over actual stock machine worker."""
from contextlib import ExitStack,contextmanager,nullcontext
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
            if self.mode=='label_unsupported' and label is not None:
                assert label=='Who bought the oven?'
                result={'verdict':dict(decision='no',reason='unsupported',hint=None)}
            if (self.mode=='label_no' and label is not None) or self.mode=='stale_before_repair':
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
        if phase in ('label_no','label_unsupported'):
            self.assertEqual(tuple(self.status()),('completed',None))
            first,sibling=(self.service.queue.get(e) for e in ids)
            self.assertEqual((first.status,sibling.status),('completed','completed'))
            self.assertEqual(first.extracted_ids,[])
            self.assertEqual(sibling.extracted_ids,[prior.id])
            [observation]=self.service.source(ids[0])['review_observations']
            self.assertEqual(observation['draft']['text'],texts[0])
            self.assertEqual(observation['draft']['question'],label)
            self.assertEqual(observation['status'],'unverified')
            self.assertEqual(observation['review'],'disagreed')
            self.assertEqual(observation['reasons'],['unsupported' if phase=='label_unsupported' else 'does_not_cover'])
            self.assertEqual([b['event_id'] for b in observation['bases']],[ids[0]])
            raw_history=self.service.source(ids[0],section='review_observations')
            self.assertEqual(json.loads(raw_history['content']),[observation])
            self.assertEqual(self.service.thoughts.list_thoughts(),[prior])
            self.assertFalse(run_next(self.config,self.store,lambda:False,capture_cycle=runner,
                                     _native_checked_window=True))
            return
        if phase is not None and phase not in ('label_valid','incomplete_create','reordered_create'):
            code=({'label_malformed':'batch_checked_checker_wire_or_verdict',
                   'label_main_rewrite':'batch_source_assertion_plan','incomplete_yes':'batch_source_assertion_plan',
                   'incomplete_twice':'batch_source_assertion_plan','post_yes_pin':'batch_source_assertion_plan',
                   'stale_after_checker':'batch_source_assertion_plan','stale_before_repair':'batch_source_assertion_plan',
                   'label_wrong_scope':'batch_publish_drift_scope_or_material','label_stale':'batch_publish_drift_snapshot_changed'}.get(phase,'batch_checked_'+phase))
            self.assertEqual(tuple(self.status()),('blocked',code))
            self.assertEqual([j.status for j in (self.service.queue.get(e) for e in ids)],['failed','failed'])
            self.assertEqual([self.service.queue.get(e).extracted_ids for e in ids],[[],[]])
            self.assertEqual([t.id for t in self.service.thoughts.list_thoughts()],[prior.id])
            expected=(['generator','reviewer']*2 if phase in ('label_wrong_scope','label_stale','incomplete_twice')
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
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',level='WARNING') as logs:
            self.exercise(phase='label_no')
        terminal=json.loads(logs.records[-1].getMessage().split(': ',1)[1])
        self.assertEqual((terminal['terminal'],terminal['code']),('completed',None))
        self.assertEqual(terminal['review_disagreements'],[dict(slot=0,lane='native_checked',
            step='native_repair_unchanged',reasons=['does_not_cover'])])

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

    def test_unsupported_fixed_source_question_is_not_published_as_fact(self):
        self.exercise(phase='label_unsupported')

    def test_explicit_checker_no_for_fixed_source_question_is_saved_as_unverified(self):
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
                self.assertEqual(db.execute('select count(*) from memory_thought_versions').fetchone()[0],4 if mode=='no' else 1)
                self.assertEqual(db.execute("select count(*) from memory_capture_jobs where error like '%synthetic private%'").fetchone()[0],0)
        if mode=='no':
            self.assertEqual(tuple(f.status()),('completed',None))
            self.assertEqual(jobs,['completed']*4)
            self.assertEqual(len(f.service.thoughts.list_thoughts()),4)
            [observation]=f.service.source(ids[1])['review_observations']
            self.assertEqual(observation['reasons'],['unresolved'])
            self.assertEqual(observation['status'],'unverified')
            self.assertEqual(repeat_sources(f.service.thoughts,prior.id),())
            self.assertGreater(len(calls),6)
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
        child_repair=('coverage_group_fresh_repair','coverage_group_second_native_no',
                      'coverage_group_child_unchanged','coverage_group_child_partial',
                      'coverage_group_child_loses_fact')
        failing_group=('coverage_group_duplicate','coverage_group_atomic_rollback',
                       *(m for m in child_repair if m!='coverage_group_fresh_repair'))
        corrected_child='A check of the sensor took place.'
        coverage_child='The sensor was checked.'
        citation_mode=mode in ('citation_only_context','citation_same_pins','citation_unsupported',
                               'unsupported_no_delta','unsupported_unrelated')
        context_mode=mode in ('context_green','context_mixed_ordinary','context_rowid','context_fact','context_mutated','context_reorder',
                'context_lease_stale','context_position_tie','context_position_after','context_position_move',
                'context_prewrite_drift','context_prewrite_prior_completed','citation_only_context','citation_unsupported',
                'context_repair_missing_primary','context_repair_draft_contract','unsupported_unrelated')
        secondary=mode in ('fixed_label_secondary','fixed_null_secondary','fixed_label_hostile_wire',
                          'context_repair_missing_primary','context_repair_draft_contract')
        label_mode=mode in ('fixed_label','fixed_label_secondary','fixed_label_hostile_wire',
                            'fixed_label_independent_coverage','fixed_label_conflicting_coverage') or context_mode
        fixed_label='How precise was the temperature reading?' if label_mode else None
        question_schema={'type':'null'} if fixed_label is None else {'type':'string','enum':[fixed_label]}
        revision_text=('Casey checked the instrument.' if mode=='context_fact' else
                       'Casey reported that the temperature reading was an estimate.' if context_mode else self.corrected)
        original_text=revision_text if citation_mode else self.original
        initial_reason='citation_missing' if citation_mode and not mode.startswith('unsupported_') and mode!='citation_unsupported' else 'unsupported'
        ledger=[]
        old_turn=[]
        text1=('Casey, the operator checked the instrument.' if context_mode and mode!='unsupported_unrelated' else
               'The operator checked the instrument.')
        text2=('The temperature reading was an estimate and the sensor was checked.'
               if mode in ('coverage_adds_second','fixed_label_independent_coverage','fixed_label_conflicting_coverage',*failing_group,*child_repair)
               else self.corrected)
        rows=[r|{'position':i,'role':'user','actor_id':'fiction-user','scope':'own','text':text}
              for i,(r,text) in enumerate(zip(self.messages,(text1,text2)))]
        if context_mode:
            rows[0]=rows[0]|{'actor_id':'speaker-a','position':0}
            rows[1]=rows[1]|{'actor_id':'speaker-b','position':3}
            if mode=='context_rowid':
                rows=[r|{'position':None} for r in rows]
        clock='2026-03-13T09:15:00.000000+00:00'
        if mode in ('origin_clock','origin_clock_drift'):
            rows[1]=rows[1]|{'source_message_at':clock,'timezone':'Europe/Moscow'}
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
                           and self.req['draft']['text']==original_text)
                    result=dict(action='new',candidate=None,causes=[] if empty else
                                [r['option'] for r in self.req['verified_sources']])
                elif op=='assertion_choice_verdict':
                    text=self.req['proposal']['draft']['text']
                    mechanical=self.req['proposal']['mechanical']
                    causes=self.req['proposal']['causes']
                    attribution=self.req['proposal']['source_origins']
                    assert set(attribution)=={cause['event_id'] for cause in causes}
                    for cause in causes:
                        pos=ids.index(cause['event_id'])
                        source_origin={'actor':rows[pos]['actor_id'],'role':'user'}
                        if mode in ('origin_clock','origin_clock_drift') and pos==1:
                            source_origin|={'source_message_at':clock,'source_message_clock_kind':'producer',
                                            'timezone':'Europe/Moscow'}
                        if context_mode and text==revision_text and len(causes)==2:
                            source_origin|={'ground_role':'primary' if pos==1 else 'supplemental_attribution'}
                        assert attribution[cause['event_id']]==source_origin
                    assert 'Origins alone cannot supply' in self.req['instruction']
                    if context_mode and text==revision_text and len(causes)==2:
                        assert len(causes)==2 and 'never as evidence of another fact' in self.req['instruction']
                        with owner.store.transaction(write=True) as db:
                            if mode=='context_mutated':
                                db.execute('UPDATE memory_raw_events SET actor=? WHERE id=?',('different-speaker',ids[0]))
                            elif mode=='context_reorder':
                                db.execute('UPDATE memory_capture_batch_members SET ordinal=5 WHERE event_id=?',(ids[0],))
                            elif mode=='context_lease_stale':
                                db.execute('UPDATE memory_capture_jobs SET lease_token=? WHERE event_id=?',('different-lease',ids[0]))
                            elif mode in ('context_position_tie','context_position_after','context_position_move'):
                                pos={'context_position_tie':3,'context_position_after':4,'context_position_move':1}[mode]
                                db.execute('UPDATE memory_event_positions SET position=? WHERE event_id=?',(pos,ids[0]))
                    if text==owner.corrected and mode in ('origin_actor_drift','origin_scope_drift','origin_clock_drift','origin_witness_drift'):
                        with owner.store.transaction(write=True) as db:
                            if mode=='origin_actor_drift':
                                db.execute('UPDATE memory_raw_events SET actor=? WHERE id=?',('stale-speaker',ids[1]))
                            elif mode=='origin_scope_drift':
                                db.execute('UPDATE memory_raw_events SET scope=? WHERE id=?',('outside',ids[1]))
                            elif mode=='origin_witness_drift':
                                db.execute('UPDATE memory_raw_events SET source=? WHERE id=?',('urn:unmatched-authority',ids[1]))
                            else:
                                info=json.loads(db.execute('SELECT metadata FROM memory_raw_events WHERE id=?',
                                                           (ids[1],)).fetchone()[0])
                                info['timezone']='UTC'
                                db.execute('UPDATE memory_raw_events SET metadata=? WHERE id=?',(json.dumps(info),ids[1]))
                    old_choice=text==original_text and (not citation_mode or len(causes)==1)
                    if old_choice:
                        old_turn.append(self.id)
                    elif mode=='wrong_checker_turn' and text==owner.corrected:
                        returned_id=old_turn[0]  # stale approval bound to initial draft's wire turn
                    deny=(not mechanical['ready_to_write'] or old_choice
                          or mode=='second_no' and text==owner.corrected
                          or mode in child_repair and text==coverage_child
                          or mode=='coverage_group_second_native_no' and text==corrected_child
                          or mode in ('context_fact','unsupported_unrelated') and text==revision_text)
                    result={'verdict':dict(decision='no',reason=initial_reason,hint='Keep only what the source supports.')
                            if deny else dict(decision='yes')}
                elif op=='construct':
                    feedback=self.req['source_revision']
                    assert feedback=={'previous':{'text':original_text,'question':fixed_label},
                                      'checker':{'reason':initial_reason,'hint':'Keep only what the source supports.'}}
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
                    }.get(mode,draft(revision_text,*([sibling,target] if context_mode else [target]))|{'question':fixed_label})
                    result=body(output) if mode!='empty' else body()
                elif op=='verify':
                    slots=[slot for slot,_ in self.req['offered']]
                    if mode=='coverage_group_duplicate' and 'recovered_source_distinctness' in self.req:
                        result={'accepted':[slots[0]],'objections':[{'slot':slots[1],
                            'option':self.req['recovered_source_distinctness'][0],'reason':'scope_mismatch',
                            'repair_hint':'The second draft only paraphrases the first.'}]}
                    elif secondary and sum(p['operation']=='verify' for _,p,_ in ledger)==1:
                        assert slots==[0]
                        result={'accepted':[],'objections':[{'slot':0,'option':self.req['offered'][0][1]['support_fragments'][0],
                            'reason':'missing_meaning','repair_hint':'Preserve that the reading was only an estimate.'}]}
                    elif mode=='unrelated':
                        result={'accepted':[],'objections':[{'slot':slots[0],'option':self.req['offered'][0][1]['support_fragments'][0],
                            'reason':'unsupported_claim','repair_hint':'Remove unsupported statement.'}]}
                    else:
                        if mode=='fixed_label_independent_coverage' and slots==[1]:
                            assert 'fixed_revision_questions' not in self.req
                            assert self.req['offered'][0][1]['question']=='What else was checked?'
                        result={'accepted':slots,'objections':[]}
                elif op=='source_coverage':
                    first_coverage=sum(p['operation']=='source_coverage' for _,p,_ in ledger)==1
                    omitted=(mode=='coverage_gap' or mode=='coverage_group_child_loses_fact'
                             and any('previous_group' in p for _,p,_ in ledger)
                             or mode in ('coverage_adds_second','fixed_label_independent_coverage',
                                'fixed_label_conflicting_coverage',*failing_group,*child_repair) and first_coverage)
                    result={'omissions':[{'option':self.req['primary_options'][0],'hint':'Preserve the grounded qualification.'}]} if omitted else {'omissions':[]}
                elif op=='repair_structure' and 'previous_group' in self.req:
                    assert mode in child_repair
                    assert self.req['rejected_group_slot']==1
                    assert self.req['checker_feedback']['reason']=='unsupported'
                    assert self.req['checker_feedback']['hint']=='Keep only what the source supports.'
                    (one,prior1),(two,prior2)=self.req['previous_group']
                    assert (one,two)==(0,1)
                    assert (prior1['text'],prior2['text'])==(revision_text,coverage_child)
                    assert all(d.get('question') is None for d in (prior1,prior2))
                    repaired=[dict(prior1),dict(prior2,text=(
                        coverage_child if mode=='coverage_group_child_unchanged' else corrected_child))]
                    if mode=='coverage_group_child_partial':
                        repaired.pop()
                    result=body(*repaired)
                elif op=='repair_structure' and mode in ('unsupported_option','foreign_origin','fixed_label_hostile_wire',
                                               'context_repair_missing_primary','context_repair_draft_contract'):
                    if mode=='fixed_label_hostile_wire':
                        assert self.params['outputSchema']['properties']['thoughts']['items']['properties']['question']==question_schema
                    result=self.req['rejected_body']
                elif op=='repair' and secondary:
                    schema=self.params['outputSchema']['properties']['0']['properties']['question']
                    label=(fixed_label if schema==question_schema and mode!='fixed_label_hostile_wire'
                           else 'What instrument was used?')
                    option={'context_repair_missing_primary':0,'context_repair_draft_contract':999}.get(
                        mode,self.req['objections'][0]['option'])
                    result={'0':draft(revision_text,option)|{'question':label}}
                elif op=='repair' and mode=='unrelated':
                    result={str(x['slot']):draft('The refrigerator is new.',x['option'])
                            for x in self.req['objections']}
                elif op=='source_coverage_repair' and mode in ('coverage_gap','coverage_adds_second',
                                    'fixed_label_independent_coverage','fixed_label_conflicting_coverage',*failing_group,*child_repair):
                    label=(fixed_label if mode=='fixed_label_conflicting_coverage' else
                            'What else was checked?' if mode=='fixed_label_independent_coverage' else None)
                    assert 'fixed_revision_questions' not in self.req
                    wording=('The temperature was only estimated.' if mode=='coverage_group_duplicate' else
                             'The sensor was checked.')
                    result=body(draft(wording,self.req['omissions'][0]['option'])|{'question':label})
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
                yield Cycle(body(draft(self.previous,0),draft(original_text,1)|{'question':fixed_label}))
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
        original_fence=binding._RevisionContextFence.assert_batch
        prewrite=[]
        witness_sequence=[]
        def fence_check(fence,db,*,active):
            if fence.queue.store._writing:
                status=db.execute('SELECT status FROM memory_capture_jobs WHERE event_id=?',(ids[0],)).fetchone()[0]
                witness_sequence.append((db.in_transaction,active,status))
                if mode in ('context_prewrite_drift','context_prewrite_prior_completed') and active and not prewrite:
                    prewrite.append(True)
                    if mode=='context_prewrite_drift':
                        db.execute('UPDATE memory_event_positions SET position=? WHERE event_id=?',(3,ids[0]))
                    else:
                        db.execute("UPDATE memory_capture_jobs SET status='completed',lease_token=NULL,lease_until=NULL "
                                   'WHERE event_id=?',(ids[0],))
            return original_fence(fence,db,active=active)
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
              patch.object(binding,'review_claimed_create',reviewed),
              patch.object(binding._RevisionContextFence,'assert_batch',fence_check),
              ExitStack() as fixture):
            if mode=='coverage_group_atomic_rollback':
                from .capture_question_research import PreparedProcessing
                from .model import ModelError
                stock_commit=PreparedProcessing.commit
                def reject_second(plan,**kwargs):
                    if plan.verified[0][0]['text']=='The sensor was checked.':
                        owner.assertTrue(owner.store._connection.in_transaction)
                        owner.assertTrue(any(row.text==owner.corrected for row in owner.service.thoughts.list_thoughts()))
                        raise ModelError('synthetic rollback after first recovered child')
                    return stock_commit(plan,**kwargs)
                fixture.enter_context(patch.object(PreparedProcessing,'commit',reject_second))
            if mode=='context_mixed_ordinary':
                from .thought_processing import TracedThoughtWorker
                original_init=TracedThoughtWorker.__init__
                def with_ordinary_first(worker,*args,**kwargs):
                    kwargs['_checked_window_eligibility']=lambda event,drafts:event.id!=ids[0]
                    return original_init(worker,*args,**kwargs)
                def ordinary_provider_free(worker,event,drafts):
                    self.assertEqual(event.id,ids[0])
                    return None
                fixture.enter_context(patch.object(TracedThoughtWorker,'__init__',with_ordinary_first))
                fixture.enter_context(patch.object(TracedThoughtWorker,'_prepare_source_assertions',
                                                    ordinary_provider_free))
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
        if mode in ('coverage_adds_second','fixed_label_independent_coverage','coverage_group_fresh_repair'):
            self.assertEqual(tuple(self.status()),('completed',None))
            self.assertEqual([j.status for j in outcomes],['completed']*2)
            self.assertEqual(version_count,3)
            accepted={row.text:row for row in self.service.thoughts.list_thoughts()}
            expected_child=corrected_child if mode=='coverage_group_fresh_repair' else coverage_child
            self.assertEqual(set(accepted),{self.previous,self.corrected,expected_child})
            for text in (self.corrected,expected_child):
                found=accepted[text]
                self.assertEqual(found.version,1)
                self.assertEqual(found.origin['event_id'],ids[1])
                self.assertEqual(found.origin['actor'],rows[1]['actor_id'])
                self.assertEqual([(b['event_id'],b['meaning']) for b in found.bases],[(ids[1],text2)])
            self.assertEqual(accepted[self.corrected].question,fixed_label)
            self.assertEqual(accepted[expected_child].question,'What else was checked?' if fixed_label else None)
            emitted=[req['proposal']['draft']['text'] for role,req,_ in ledger
                     if role=='reviewer' and req['operation']=='assertion_choice_verdict']
            expected=[self.previous,original_text,self.corrected,coverage_child]
            if mode=='coverage_group_fresh_repair':
                expected.extend((self.corrected,corrected_child))
            self.assertEqual(emitted,expected)
            return
        if mode in ('green','fixed_label','empty_attempt_if_redundant','origin_clock','context_green','context_mixed_ordinary','context_rowid',
                    'fixed_label_secondary','fixed_null_secondary','citation_only_context','citation_unsupported'):
            self.assertEqual(tuple(self.status()),('completed',None))
            self.assertEqual([j.status for j in outcomes],['completed']*2)
            self.assertEqual(version_count,2)
            actual={t.text:[b['event_id'] for b in t.bases] for t in self.service.thoughts.list_thoughts()}
            self.assertEqual(actual,{self.previous:[ids[0]],revision_text:ids if context_mode else [ids[1]]})
            for thought in self.service.thoughts.list_thoughts():
                target=0 if thought.text==self.previous else 1
                self.assertEqual(thought.origin['event_id'],ids[target])
                targets=(0,1) if context_mode and target==1 else (target,)
                self.assertEqual([(b['event_id'],b['span'],b['meaning']) for b in thought.bases],
                    [(ids[k],{'start':0,'end':len((text1,text2)[k])},(text1,text2)[k]) for k in targets])
            self.assertEqual(next(t.question for t in self.service.thoughts.list_thoughts() if t.text==revision_text),fixed_label)
            packets=[p['proposal'] for _,p,_ in ledger if p['operation']=='assertion_choice_verdict']
            expected=[original_text,revision_text]
            if mode!='context_mixed_ordinary':
                expected.insert(0,self.previous)
            self.assertEqual([p['draft']['text'] for p in packets],expected)
            if context_mode:
                self.assertEqual([b['event_id'] for b in packets[-1]['causes']],ids)
                self.assertEqual(witness_sequence,[(True,True,'running'),(True,False,'completed')])
            else:
                self.assertEqual(packets[1]['causes'],packets[2]['causes'])
            self.assertNotEqual(packets[-2]['snapshot'],packets[-1]['snapshot'])
            operations=[p['operation'] for _,p,_ in ledger]
            self.assertIn('verify',operations)
            self.assertIn('source_coverage',operations)
            if secondary:
                actual=[p for _,p,_ in ledger if p['operation']=='verify']
                self.assertEqual(len(actual),2)
                self.assertTrue(all(p['fixed_revision_questions']=={'0':fixed_label} for p in actual))
                self.assertTrue(all(p['offered'][0][1]['question']==fixed_label for p in actual))
                self.assertTrue(all(p['draft'].get('question')==fixed_label for p in packets[1:]))
            self.assertNotIn('assertion_choice_proposal',operations)
        elif mode in ('citation_same_pins','context_fact','weak_format','coverage_group_second_native_no',
                        'unchanged','second_no','unrelated','unsupported_no_delta','unsupported_unrelated'):
            self.assertEqual(tuple(self.status()),('completed',None))
            self.assertEqual([j.status for j in outcomes],['completed']*2)
            self.assertEqual(version_count,1)
            self.assertEqual(outcomes[1].extracted_ids,[])
            [observation]=self.service.source(ids[1])['review_observations']
            self.assertEqual(observation['status'],'unverified')
            self.assertTrue(any(b['event_id']==ids[1] for b in observation['bases']))
            if mode=='coverage_group_second_native_no':
                self.assertEqual(observation['reasons'],['unsupported'])
            if mode in ('context_fact','unsupported_unrelated','unsupported_no_delta'):
                self.assertEqual(observation['reasons'],['unsupported'])
                checker=[p['proposal'] for _,p,_ in ledger if p['operation']=='assertion_choice_verdict']
                self.assertEqual(len(checker),2 if mode=='unsupported_no_delta' else 3)
                if mode=='unsupported_unrelated':
                    self.assertEqual(checker[1]['draft']['text'],checker[2]['draft']['text'])
                    self.assertEqual([b['event_id'] for b in checker[2]['causes']],ids)
            if mode=='citation_same_pins':
                self.assertEqual(observation['reasons'],['citation_missing'])
        else:
            self.assertEqual(self.status()[0],'blocked')
            self.assertNotIn('review_observations',self.service.source(ids[1]))
            if mode=='stale_approval_material':
                self.assertEqual(self.status()[1],'batch_publish_drift_snapshot_changed')
            if mode in ('origin_actor_drift','origin_scope_drift','origin_clock_drift','origin_witness_drift',
                        'context_mutated','context_reorder','context_lease_stale','context_position_tie','context_position_after','context_position_move'):
                self.assertEqual(self.status()[1],'batch_source_assertion_plan')
            if mode=='fixed_label_hostile_wire':
                self.assertEqual(self.status()[1],'batch_source_source_review')
                self.assertEqual(sum(p['operation']=='assertion_choice_verdict' for _,p,_ in ledger),2)
            if mode in ('context_prewrite_drift','context_prewrite_prior_completed'):
                self.assertEqual(prewrite,[True])
                self.assertEqual(self.status()[1],'batch_LeaseLost')
                self.assertEqual(witness_sequence,[(True,True,'running')])
                with self.store.transaction() as sql:
                    self.assertEqual(sql.execute('SELECT position FROM memory_event_positions WHERE event_id=?',
                                                 (ids[0],)).fetchone()[0],0)
            if mode in ('unsupported_option','foreign_origin','unrelated','coverage_gap'):
                self.assertNotEqual(self.status()[1],'provider_outcome_unknown')
            self.assertEqual([j.status for j in outcomes],['failed']*2)
            self.assertEqual(version_count,0)
            self.assertEqual([j.extracted_ids for j in outcomes],[[],[]])
            if mode in failing_group:
                reviewed=[req['proposal']['draft']['text'] for _,req,_ in ledger
                          if req['operation']=='assertion_choice_verdict']
                expected=[self.previous,original_text]
                if mode!='coverage_group_duplicate':
                    expected.extend((self.corrected,coverage_child))
                if mode=='coverage_group_second_native_no':
                    expected.extend((self.corrected,corrected_child))
                self.assertEqual(reviewed,expected)
                self.assertEqual(self.status()[1],{
                    'coverage_group_duplicate':'batch_source_source_review',
                    'coverage_group_second_native_no':'batch_semantic_no_unsupported',
                    'coverage_group_child_unchanged':'batch_source_source_review',
                    'coverage_group_child_partial':'batch_source_source_review',
                    'coverage_group_child_loses_fact':'batch_source_source_review',
                    'coverage_group_atomic_rollback':'batch_source_atomic_publish'}[mode])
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

    def test_independent_facts_found_during_revision_reach_fresh_native_check(self):
        self.run_case('coverage_adds_second')

    def test_recovered_group_rejects_duplicate_paraphrase_before_native_choices(self):
        self.run_case('coverage_group_duplicate')

    def test_recovered_child_no_returns_entire_group_to_main_and_rechecks_both(self):
        self.run_case('coverage_group_fresh_repair')

    def test_recovered_child_repair_cannot_reoffer_unchanged_rejected_claim(self):
        self.run_case('coverage_group_child_unchanged')

    def test_recovered_child_repair_cannot_drop_a_slot(self):
        self.run_case('coverage_group_child_partial')

    def test_recovered_child_repair_cannot_omit_durable_meaning(self):
        self.run_case('coverage_group_child_loses_fact')

    def test_recovered_group_keeps_no_partial_writes_on_independent_native_no(self):
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',level='WARNING') as captured:
            self.run_case('coverage_group_second_native_no')
        terminal=json.loads(captured.records[-1].getMessage().split(': ',1)[1])
        self.assertEqual([(row['round'],row['member'],row['outcome'],row['reason']) for row in
                terminal['group_checks']],[(0,0,'yes',None),(0,1,'no','unsupported'),
                                            (1,0,'yes',None),(1,1,'no','unsupported')])


    def test_recovered_group_rolls_back_first_write_if_second_publish_fails(self):
        self.run_case('coverage_group_atomic_rollback')

    def test_revision_guard_disambiguates_unchanged_from_many(self):
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',level='WARNING') as logs:
            self.run_case('unchanged')
        report=json.loads(logs.records[0].getMessage().split(': ',1)[1])
        self.assertEqual(report['review_disagreements'],[dict(slot=1,lane='native_checked',
            step='source_revision_unchanged_text',reasons=['unsupported'])])

    def test_revision_guard_keeps_text_and_source_values_out_of_categories(self):
        from types import SimpleNamespace
        from .native_assertion_check import source_revision_rejection
        event=SimpleNamespace(id='SENSITIVE_MEMBER')
        old={'text':'SENSITIVE_OLD','question':'SENSITIVE_QUESTION'}
        new={'text':'SENSITIVE_REWRITTEN','question':old['question']}
        basis={'event_id':event.id,'span':{'start':0,'end':1},'meaning':'SENSITIVE_LITERAL'}
        pair=(new,[basis])
        self.assertIsNone(source_revision_rejection(event,[pair],old))
        for values,expected in [
                ([], 'source_revision_empty'),
                ([pair,pair], 'source_revision_many'),
                ([(new|{'event_time':{}},[basis])], 'source_revision_dated'),
                ([(new,[basis|{'event_id':'unowned'}])], 'source_revision_nonlocal_span'),
                ([(new|{'question':None},[basis])], 'source_revision_fixed_question_changed'),
                ([(old|{'text':' sensitive_old  '},[basis])], 'source_revision_unchanged_text')]:
            result=source_revision_rejection(event,values,old)
            self.assertEqual(result,expected)
            self.assertNotIn('SENSITIVE',result)

    def test_stock_clock_and_actor_role_pass_only_from_selected_original(self):self.run_case('origin_clock')
    def test_actor_drift_after_ready_yes_invalidates_checker_authority(self):self.run_case('origin_actor_drift')
    def test_clock_drift_after_ready_yes_invalidates_checker_authority(self):self.run_case('origin_clock_drift')
    def test_scope_drift_blocks_even_a_mechanically_ready_yes(self):self.run_case('origin_scope_drift')

    def test_closed_catalog_projects_only_selected_actor_not_raw_metadata(self):
        from .native_assertion_check import ClosedCatalog, _source_review_origin
        selected=_source_review_origin('actor-a','urn:private-source',{'role':'user','token':'secret-example'})
        other=_source_review_origin('actor-b','urn:private-source',{'role':'assistant'})
        entries=[(0,'a','Literal A',0,9),(1,'b','Literal B',0,9)]
        origin=ClosedCatalog([],entries,exact_read_snapshot='a'*64,source_origins={'a':selected,'b':other})
        plain=ClosedCatalog([],entries,exact_read_snapshot='a'*64)
        proposal=dict(action='new',candidate=None,causes=[0])
        actual=origin.project(proposal)
        self.assertEqual(actual['causes'],plain.project(proposal)['causes'])
        self.assertEqual(actual['source_origins'],{'a':{'actor':'actor-a','role':'user'}})
        self.assertNotEqual(actual['snapshot'],plain.project(proposal)['snapshot'])
        self.assertNotIn('source_origins',origin.project(proposal|{'causes':[4]}))
        with self.assertRaises(ValueError):
            ClosedCatalog([],entries,exact_read_snapshot='a'*64,source_origins={'x':selected})
        with self.assertRaises(ValueError):
            ClosedCatalog([],entries,exact_read_snapshot='a'*64,source_origins={'a':selected|{'token':'secret'}})

    def test_same_visible_origin_with_changed_authority_witness_denies_yes(self):self.run_case('origin_witness_drift')

    def test_contextual_name_requires_prior_address_and_exact_target(self):self.run_case('context_green')
    def test_contextual_proof_survives_ordinary_provider_free_plan(self):self.run_case('context_mixed_ordinary')
    def test_context_cannot_supply_the_entire_fact_absent_from_primary(self):self.run_case('context_fact')
    def test_context_raw_drift_after_yes_blocks_all_publication(self):self.run_case('context_mutated')
    def test_context_moved_after_target_blocks_all_publication(self):self.run_case('context_reorder')
    def test_context_lease_drift_after_yes_blocks_all_publication(self):self.run_case('context_lease_stale')

    def test_context_bound_to_stored_position_cannot_move_even_if_still_earlier(self):self.run_case('context_position_move')
    def test_context_position_tie_is_not_earlier(self):self.run_case('context_position_tie')
    def test_context_position_moved_later_is_denied(self):self.run_case('context_position_after')
    def test_context_without_positions_uses_original_raw_rowid(self):self.run_case('context_rowid')

    def test_context_drift_detected_before_first_atomic_write(self):self.run_case('context_prewrite_drift')

    def test_context_prior_completed_before_collective_check_is_denied(self):self.run_case('context_prewrite_prior_completed')

    def test_secondary_revision_repairs_cannot_rewrite_fixed_question(self):self.run_case('fixed_label_secondary')
    def test_secondary_revision_cannot_invent_question_when_original_was_null(self):self.run_case('fixed_null_secondary')
    def test_nonconforming_fixed_label_wire_cannot_reach_second_checker(self):self.run_case('fixed_label_hostile_wire')

    def test_independent_coverage_label_does_not_inherit_fixed_revision_question(self):
        self.run_case('fixed_label_independent_coverage')

    def test_coverage_cannot_duplicate_or_replace_fixed_revision_question(self):
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',level='WARNING') as logs:
            self.run_case('fixed_label_conflicting_coverage')
        record=json.loads(logs.records[0].getMessage().split(': ',1)[1])
        self.assertEqual(record['code'],'batch_source_source_review')

    def test_citation_only_repair_can_keep_text_after_additional_exact_prior_pin(self):self.run_case('citation_only_context')
    def test_citation_only_repair_cannot_reoffer_same_exact_pins(self):self.run_case('citation_same_pins')
    def test_unsupported_same_text_can_be_freshly_checked_after_new_relevant_pin(self):
        self.run_case('citation_unsupported')
    def test_unsupported_same_text_and_same_pins_cannot_return_to_checker(self):
        self.run_case('unsupported_no_delta')
    def test_unsupported_same_text_with_unrelated_pin_can_still_fail_independent_recheck(self):
        self.run_case('unsupported_unrelated')
    def test_citation_only_pin_permutation_is_not_new_material(self):
        from types import SimpleNamespace
        from .native_assertion_check import source_revision_rejection
        event=SimpleNamespace(id='target')
        draft={'text':'same meaning','question':None}
        first={'event_id':'target','span':{'start':0,'end':2},'meaning':'ab'}
        second={'event_id':'target','span':{'start':2,'end':4},'meaning':'cd'}
        for reason in ('citation_missing','unsupported'):
            self.assertEqual(source_revision_rejection(event,[(draft,[second,first])],draft,
                previous_bases=(first,second),review_reason=reason),'source_revision_unchanged_text')
        self.assertEqual(source_revision_rejection(event,[(draft,[second,first,first])],draft,
            previous_bases=(first,),review_reason='unsupported'),'source_revision_unchanged_text')
        self.assertEqual(source_revision_rejection(event,[(draft,[second,first])],draft,
            previous_bases=(first,),review_reason='does_not_cover'),'source_revision_unchanged_text')

    def test_final_structural_repair_discerns_missing_primary_from_invalid_handle(self):
        mapping={'context_repair_missing_primary':'source_revision_repair_missing_primary',
                 'context_repair_draft_contract':'source_revision_repair_draft_contract'}
        # Exercise one negative through the complete stock worker/lease/rollback.
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',level='WARNING') as logs:
            self.run_case('context_repair_missing_primary')
        record=json.loads(logs.records[0].getMessage().split(': ',1)[1])
        self.assertEqual((record['code'],record['step']),
                         ('batch_source_source_review',mapping['context_repair_missing_primary']))

    def test_final_structural_repair_invalid_handle_has_separate_category(self):
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',level='WARNING') as logs:
            self.run_case('context_repair_draft_contract')
        record=json.loads(logs.records[0].getMessage().split(': ',1)[1])
        self.assertEqual((record['code'],record['step']),
                         ('batch_source_source_review','source_revision_repair_draft_contract'))

    def test_final_structural_repair_wrong_fixed_question_has_separate_category(self):
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',level='WARNING') as logs:
            self.run_case('fixed_label_hostile_wire')
        record=json.loads(logs.records[0].getMessage().split(': ',1)[1])
        self.assertEqual((record['code'],record['step']),
                         ('batch_source_source_review','source_revision_fixed_label_contract'))

    def test_valid_semantic_objections_exhaustion_distinct_from_parse(self):
        with self.assertLogs('prototypes.assertion_memory.batch_attempt_diagnostics',level='WARNING') as logs:
            self.run_case('unrelated')
        record=json.loads(logs.records[0].getMessage().split(': ',1)[1])
        self.assertEqual(record['review_disagreements'][0]['step'],'source_revision_verify_unresolved')
