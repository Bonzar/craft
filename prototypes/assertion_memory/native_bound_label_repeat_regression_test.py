"""Saved two-turn scenario; deterministic provider fixture, actual batch admission/worker."""
from contextlib import contextmanager,nullcontext
from unittest import TestCase
import json
from .capture_batch import run_next
from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_craft_runner import NativeSession
from .native_checked_main_wire_test import Peer
from .tests import test_capture_batch as stock_fixture
from .tests.test_source_window import Cycle,body,draft
from .processing_provenance import repeat_sources

class LabelRepeatPeer(Peer):
    def events(self):
        if self.role=='generator' and self.req['draft'].get('question'):
            req=self.req
            prior=next(row for row in req['comparison'] if 'checklist' in row['text'])
            use_new=self.mode=='changed_new'
            result=dict(action='new' if use_new else 'repeat',candidate=None if use_new else prior['option'],
                        causes=[99999] if self.mode=='false_yes' else
                        [row['option'] for row in req['verified_sources']])
            self._notification({'jsonrpc':'2.0','id':'tool-fixture','method':'item/tool/call',
                'params':dict(threadId=self.params['threadId'],turnId=self.id,callId='fixture',
                    namespace=None,tool='frozen_validate',arguments={'proposal':result})})
            self.host_report=json.loads(self.tool_response['result']['contentItems'][0]['text'])
        elif self.role=='reviewer' and self.req['proposal'].get('draft',{}).get('question'):
            packet=self.req['proposal']
            prompt=self.req['instruction']
            assert 'exact existing text at the selected ID and version independently answers' in prompt
            assert 'original source spans independently support' in prompt
            assert 'do not add a question alias' in prompt
            if self.mode in ('false_yes','changed_repeat'):
                assert self.params['outputSchema']['properties']['verdict']['properties']['decision']['enum']==['no']
                category=('assertion_cause_unavailable' if self.mode=='false_yes' else
                          'source_question_repeat_target_changed')
                assert packet['mechanical']=={'ready_to_write':False,'category':category}
                result={'verdict':{'decision':'yes'}}
            else:
                assert packet['mechanical']=={'ready_to_write':True,'category':'ready'}
                if packet['action']=='repeat':
                    assert packet['candidate']['version']==1
                    assert packet['candidate']['text']==packet['draft']['text']
                    assert packet['causes'][0]['event_id']!=packet['candidate']['thought_id']
                    assert packet['causes'][0]['text']==packet['draft']['text']
                result=({'verdict':dict(decision='no',reason='does_not_cover',hint='This question is not answered.')}
                        if self.mode=='uncovered' else {'verdict':{'decision':'yes'}})
        else:
            yield from super().events()
            return
        yield 'turn/completed',{'threadId':self.params['threadId'],
            'turn':{'id':self.id,'status':'completed','items':[
            {'id':'final','type':'agentMessage','phase':'final_answer','text':json.dumps(result)}]}}


class BoundLabelRepeatRegression(TestCase):
    setUp=stock_fixture.CaptureBatchTest.setUp
    capture=stock_fixture.CaptureBatchTest.capture
    status=stock_fixture.CaptureBatchTest.status

    def test_covered_label_repeats_existing_version_without_creating_alias(self):
        self.exercise('covered')

    def test_uncovered_label_with_exact_fact_is_rejected_by_semantic_reviewer(self):
        self.exercise('uncovered')

    def test_false_yes_cannot_authorize_a_fabricated_source_handle(self):
        self.exercise('false_yes')

    def test_false_yes_cannot_authorize_changed_target_as_repeat(self):
        self.exercise('changed_repeat')

    def test_changed_new_provenance_does_not_overwrite_prior(self):
        self.exercise('changed_new')

    def exercise(self,mode):
        texts=['The east lamp uses a 7-watt bulb.',
               'The signed service checklist is stored in the cabinet.']
        prior_text=(texts[1] if not mode.startswith('changed_') else
                    'The signed service checklist is stored in the office.')
        old=self.service.queue.capture_event(self.session,'preexisting-synthetic-prior',prior_text,
               source='urn:synthetic:verified-old',scope='own',actor='synthetic-author')
        prior=self.service.thoughts.publish(old.prompt,origin={'kind':'source_interpretation',
            'event_id':old.id,'scope':'own','session_id':self.session},metadata={'verification':'accepted'},
            bases=[dict(event_id=old.id,span={'start':0,'end':len(old.prompt)},meaning=old.prompt)])
        ids=[r['event']['id'] for r in self.capture([
            r|{'position':i+1,'role':'user','actor_id':'synthetic-author','scope':'own','text':texts[i]}
            for i,r in enumerate(self.messages)])['receipts']]
        calls=[]
        sessions=[]
        peers=[]
        def lane(role):
            stats=dict(operations=[],turn_ids={role:[]},tool_results=[])
            peer=LabelRepeatPeer(role,calls,mode)
            peers.append(peer)
            return nullcontext(NativeSession(peer,role,stats,role,external=True))
        @contextmanager
        def cycle(event_id):
            sessions.append(event_id)
            if len(sessions)==1:
                second=draft(texts[1],1)
                second['question']=('Who signed the checklist?' if mode=='uncovered'
                                    else 'Where is the signed service checklist stored?')
                yield Cycle(body(draft(texts[0],0),second))
            else:
                with FrozenApplicationCycle(lambda:lane('generator'),lambda:lane('reviewer')) as native:
                    yield native
        self.assertTrue(run_next(self.config,self.store,lambda:False,capture_cycle=cycle,
                                _native_checked_window=True))
        self.assertEqual([self.service.queue.get_event(e).prompt for e in ids],texts)
        self.assertEqual(self.service.thoughts.get(prior.id),prior)
        self.assertEqual([role for role,_,_ in calls],
                         ['generator','reviewer','generator','reviewer']+(['generator'] if mode=='uncovered' else []))
        self.assertEqual(peers[2].host_report,calls[3][1]['proposal']['mechanical'])
        if mode in ('covered','changed_new'):
            self.assertEqual(tuple(self.status()),('completed',None))
            self.assertEqual([self.service.queue.get(e).status for e in ids],['completed','completed'])
            [new]=self.service.queue.get(ids[0]).extracted_ids
            self.assertEqual(self.service.thoughts.get(new).bases[0]['event_id'],ids[0])
            [resolved]=self.service.queue.get(ids[1]).extracted_ids
            if mode=='covered':
                self.assertEqual(resolved,prior.id)
                self.assertEqual([x['event_id'] for x in repeat_sources(self.service.thoughts,prior.id)],[ids[1]])
                self.assertEqual(len(self.service.thoughts.list_thoughts()),2)
            else:
                self.assertNotEqual(resolved,prior.id)
                self.assertEqual(self.service.thoughts.get(resolved).bases[0]['event_id'],ids[1])
                self.assertEqual(self.service.thoughts.get(resolved).text,texts[1])
                self.assertEqual(len(self.service.thoughts.list_thoughts()),3)
            with self.store.transaction() as sql:
                self.assertEqual(sql.execute('SELECT count(*) FROM memory_thought_aliases').fetchone()[0],0)
                self.assertEqual(sql.execute('SELECT count(*) FROM memory_thought_reuse_checks').fetchone()[0],0)
            self.assertFalse(run_next(self.config,self.store,lambda:False,capture_cycle=cycle,
                                      _native_checked_window=True))
        else:
            self.assertEqual(self.status()[0],'blocked')
            self.assertEqual([self.service.queue.get(e).status for e in ids],['failed','failed'])
            self.assertEqual([self.service.queue.get(e).extracted_ids for e in ids],[[],[]])
            self.assertEqual([t.id for t in self.service.thoughts.list_thoughts()],[prior.id])
            self.assertEqual(repeat_sources(self.service.thoughts,prior.id),())
