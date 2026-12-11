"""Deterministic native source batch with two original synthetic rows."""
import json
from contextlib import contextmanager,nullcontext

from .capture_batch import run_next
from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_craft_runner import NativeSession
from .native_bound_label_repeat_regression_test import BoundLabelRepeatRegression, Peer,body,draft,Cycle
from .processing_provenance import repeat_sources

HINT='Select the exact currently verified source. Проверено.'

class RepairPeer(Peer):
    def events(self):
        req=self.req
        if self.role=='generator' and '7-watt' in req['draft']['text']:
            if 'repair' not in req:
                result=dict(action='new',candidate=None,causes=[])
            else:
                assert req['repair']['hint']==HINT
                assert req['repair']['reason']=='citation_missing'
                assert req['repair']['mechanical']=={
                    'ready_to_write':False,'category':'assertion_cause_unavailable'}
                assert req['repair']['previous']==dict(action='new',candidate=None,causes=[])
                assert 'fix' in req['instruction'].lower()
                causes=([req['verified_sources'][0]['option']] if self.mode=='success'
                        else [99999] if self.mode=='fabricated'
                        else [req['verified_sources'][0]['option'],99999] if self.mode=='partial_invalid'
                        else [])
                result=dict(action='new',candidate=None,causes=causes)
        elif self.role=='reviewer' and req['proposal']['mechanical']['category']=='assertion_cause_unavailable':
            assert self.params['outputSchema']['properties']['verdict']['properties']['decision']['enum']==['no']
            result={'verdict':dict(decision='no',reason='citation_missing',hint=HINT)}
        else:
            yield from super().events()
            return
        yield 'turn/completed',{'threadId':self.params['threadId'],
            'turn':{'id':self.id,'status':'completed','items':[
            {'id':'final','type':'agentMessage','phase':'final_answer','text':json.dumps(result)}]}}

from unittest import TestCase
class BoundedMainRepair(TestCase):
    setUp=BoundLabelRepeatRegression.setUp
    capture=BoundLabelRepeatRegression.capture
    status=BoundLabelRepeatRegression.status

    def test_actual_feedback_repairs_and_commits_once(self):
        self.exercise('success')

    def test_unchanged_cannot_write(self):
        self.exercise('unchanged')

    def test_fabricated_evidence_cannot_write(self):
        self.exercise('fabricated')

    def test_changed_but_invalid_basis_reaches_checker_and_retry_is_bounded(self):
        self.exercise('partial_invalid')

    def dispatch(self,cycle):
        return run_next(self.config,self.store,lambda:False,capture_cycle=cycle,_native_checked_window=True)

    def exercise(self,mode):
        texts=['The east lamp uses a 7-watt bulb.',
               'The signed service checklist is stored in the cabinet.']
        old=self.service.queue.capture_event(self.session,'preexisting-synthetic-prior',texts[1],
               source='urn:synthetic:verified-old',scope='own',actor='synthetic-author')
        prior=self.service.thoughts.publish(old.prompt,origin={'kind':'source_interpretation',
            'event_id':old.id,'scope':'own','session_id':self.session},metadata={'verification':'accepted'},
            bases=[dict(event_id=old.id,span={'start':0,'end':len(old.prompt)},meaning=old.prompt)])
        rows=[r|{'position':i+1,'role':'user','actor_id':'synthetic-author','scope':'own','text':texts[i]}
              for i,r in enumerate(self.messages)]
        ids=[r['event']['id'] for r in self.capture(rows)['receipts']]
        ledger=[]
        sessions=[]
        def lane(role):
            stats=dict(operations=[],turn_ids={role:[]},tool_results=[])
            return nullcontext(NativeSession(RepairPeer(role,ledger,mode),role,stats,role,external=True))
        @contextmanager
        def cycle(event_id):
            sessions.append(event_id)
            if len(sessions)==1:
                yield Cycle(body(draft(texts[0],0),draft(texts[1],1)))
            else:
                with FrozenApplicationCycle(lambda:lane('generator'),lambda:lane('reviewer')) as native:
                    yield native
        self.assertTrue(self.dispatch(cycle))
        jobs=[self.service.queue.get(e) for e in ids]
        self.assertEqual([self.service.queue.get_event(e).prompt for e in ids],texts)
        self.assertEqual(self.service.thoughts.get(prior.id),prior)
        self.assertGreaterEqual(len(ledger),3,'Checker NO did not reach a bounded Main repair')
        self.assertTrue(ledger[2][1].get('repair'))
        if mode=='success':
            self.assertEqual(tuple(self.status()),('completed',None))
            self.assertEqual([j.status for j in jobs],['completed','completed'])
            self.assertEqual([r for r,_,_ in ledger],['generator','reviewer']*3)
            [new]=jobs[0].extracted_ids
            self.assertEqual(jobs[1].extracted_ids,[prior.id])
            self.assertEqual(self.service.thoughts.get(new).text,texts[0])
            self.assertEqual([x['event_id'] for x in self.service.thoughts.get(new).bases],[ids[0]])
            self.assertEqual([x['event_id'] for x in repeat_sources(self.service.thoughts,prior.id)],[ids[1]])
            self.assertEqual(len(self.service.thoughts.list_thoughts()),2)
            self.assertEqual([r['event']['id'] for r in self.capture(rows)['receipts']],ids)
            self.assertFalse(run_next(self.config,self.store,lambda:False,capture_cycle=cycle,_native_checked_window=True))
        else:
            self.assertEqual(self.status()[0],'blocked')
            self.assertEqual([r for r,_,_ in ledger],
                ['generator','reviewer','generator']+(['reviewer'] if mode=='partial_invalid' else []))
            if mode=='partial_invalid':
                self.assertEqual(ledger[3][1]['proposal']['mechanical']['category'],'assertion_cause_unavailable')
                self.assertEqual(len(ledger[3][1]['proposal']['causes']),1)
            self.assertEqual([j.status for j in jobs],['failed','failed'])
            self.assertEqual([j.extracted_ids for j in jobs],[[],[]])
            self.assertEqual([t.id for t in self.service.thoughts.list_thoughts()],[prior.id])
            self.assertEqual(repeat_sources(self.service.thoughts,prior.id),())
