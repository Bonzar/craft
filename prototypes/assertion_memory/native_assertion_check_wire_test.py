"""Exercise the real protected NativeSession wire with a synthetic peer only."""
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_craft_runner import NativeSession,OUTPUT_SCHEMAS
from .model import ModelError
from .native_assertion_check import catalog_from_research


class Peer:
    process=None
    _notification=lambda *_:None
    def is_open(self):return True
    def begin_turn(self):pass
    def call(self,method,params):
        assert method=='turn/start'
        self.packet=json.loads(params['input'][0]['text'])
        self.schema=params['outputSchema']
        return {'turn':{'id':'turn-fixture'}}
    def events(self):
        # A faulty reviewer returns YES even when its output schema forbids it.
        body=(dict(verdict='same') if self.packet['operation']=='verify_target'
              else {'verdict':{'decision':'yes'}})
        yield 'turn/completed',{'threadId':'reviewer-fixture','turn':{'id':'turn-fixture','status':'completed',
           'items':[{'id':'item','type':'agentMessage','phase':'final_answer','text':json.dumps(body)}]}}


class AssertionOptionalWireTest(TestCase):
    def prepared(self, db, *, wrong_scope=False, disjoint=False, new_fixture=False):
        from .capture_question_research import QuestionResearch
        from .queue import CaptureQueue
        from .thought_service import ThoughtService
        from .thought_selection import ThoughtSelection
        from .thought_engine import ThoughtEngine
        service=ThoughtService(db)
        queue=CaptureQueue(db)
        old=queue.capture_event('scope-thread','old','The crate arrived.',
                          source='urn:synthetic:assertion',scope='own',actor='author')
        prior=service.thoughts.publish(old.prompt,origin={'kind':'source_interpretation','event_id':old.id,
            'session_id':old.session_id,'scope':old.scope},metadata={'verification':'accepted'},
            bases=[dict(event_id=old.id,span={'start':0,'end':len(old.prompt)},meaning=old.prompt)])
        fact='Seal number is 51.' if new_fixture else 'The crate arrived.'
        source=queue.capture_event('scope-thread','new',fact+' WITHHELD',
                               source='urn:synthetic:assertion',scope='own',actor='author')
        other=queue.capture_event('different-thread','other','FOREIGN MATERIAL',
                               source='urn:synthetic:assertion',scope='outside',actor='author')
        selected=ThoughtSelection(service.thoughts,scope=source.scope,session_id=source.session_id,
                                  capture_bound=True,agent_bound=True,recorded_as_of=source.recorded_at,source_time=True)
        engine=ThoughtEngine(selected,service.engine.model,service.engine.candidates,retrieval=service.engine.retrieval)
        accepted=dict(event_id=other.id if wrong_scope else source.id,
                      span={'start':19 if disjoint else 0,'end':27 if disjoint else len(fact)},
                      meaning=fact)
        research=QuestionResearch(engine,fact,assertion=({'text':fact,'question':None},[accepted],[accepted]))
        research.offer([({'role':'source','text':accepted['meaning']},accepted)])
        research.thought_ids.add(prior.id)
        self.assertIsNotNone(research.read({'action':'thought','id':prior.id}))
        research.seal()
        return service,prior,research

    def test_stock_scoped_reviewer_only_accepts_host_admitted_spans(self):
        from .storage import MemoryStore
        with MemoryStore(':memory:') as db:
            _,prior,research=self.prepared(db)
            pins=research.envelope()
            for value,expected in ((99999,False),(0,True)):
                peer=Peer()
                stats=dict(operations=[],turn_ids={'reviewer-fixture':[]},tool_results=[])
                session=NativeSession(peer,'reviewer-fixture',stats,'reviewer',external=True)
                cycle=FrozenApplicationCycle(None,None)
                cycle._envelope=pins
                with patch.object(cycle,'_review_session',return_value=session):
                    self.assertEqual(cycle._check_frozen_assertion(
                      pins,research,dict(action='repeat',candidate=1,causes=[value])),expected)
                    with self.assertRaisesRegex(ModelError,'snapshot changed'):
                        cycle._check_frozen_assertion(SimpleNamespace(digest=pins.digest),research,
                                                    dict(action='repeat',candidate=1,causes=[0]))
                self.assertEqual(stats['operations'],[('reviewer','assertion_choice_verdict')])
                self.assertEqual(peer.packet['proposal']['candidate']['version'],prior.version)
                self.assertNotIn('99999',json.dumps(peer.packet))
                self.assertNotIn('WITHHELD',json.dumps(peer.packet))
                if expected:
                    self.assertEqual(len(peer.packet['proposal']['causes']),1)
                    self.assertEqual([branch['properties']['decision']['enum'] for branch in
                                      peer.schema['properties']['verdict']['anyOf']],[['yes'],['no']])
                else:
                    self.assertEqual(peer.packet['proposal']['causes'],[])
                    self.assertEqual(peer.schema['properties']['verdict']['properties']['decision']['enum'],['no'])
                self.assertNotIn('assertion_choice_verdict',OUTPUT_SCHEMAS)

    def test_out_of_scope_or_disjoint_bases_cannot_create_catalog(self):
        from .storage import MemoryStore
        for change in (dict(wrong_scope=True),dict(disjoint=True)):
            with self.subTest(change=change), MemoryStore(':memory:') as db:
                _,_,research=self.prepared(db,**change)
                with self.assertRaises((ModelError,ValueError)):
                    catalog_from_research(research,research.envelope())

    def test_prior_edit_during_checker_fences_yes_without_publish(self):
        from .storage import MemoryStore
        with MemoryStore(':memory:') as db:
            svc,prior,research=self.prepared(db)
            pins=research.envelope()
            peer=Peer()
            original=peer.call
            def edit_after_prepare(method,params):
                reply=original(method,params)
                svc.thoughts.publish('The crate arrived sealed.',origin=prior.origin,bases=prior.bases,
                                     metadata=prior.metadata,thought_id=prior.id,expected_version=prior.version)
                return reply
            peer.call=edit_after_prepare
            stats=dict(operations=[],turn_ids={'reviewer-fixture':[]},tool_results=[])
            session=NativeSession(peer,'reviewer-fixture',stats,'reviewer',external=True)
            cycle=FrozenApplicationCycle(None,None)
            cycle._envelope=pins
            with patch.object(cycle,'_review_session',return_value=session):
                self.assertFalse(cycle._check_frozen_assertion(
                    pins,research,dict(action='repeat',candidate=1,causes=[0])))
            self.assertEqual(peer.packet['proposal']['candidate']['version'],1)
            self.assertEqual(svc.thoughts.get(prior.id).version,2)
            self.assertEqual(len(svc.thoughts.list_thoughts()),1)

    def test_stock_legacy_verifier_retains_original_wire_schema(self):
        peer=Peer()
        stats=dict(operations=[],turn_ids={'reviewer-fixture':[]},tool_results=[])
        session=NativeSession(peer,'reviewer-fixture',stats,'reviewer',external=True)
        got=session.turn({'operation':'verify_target'},tools=(),dispatch=lambda _: {})
        self.assertEqual(got,{'verdict':'same'})
        self.assertEqual(peer.schema,OUTPUT_SCHEMAS['verify_target'])

    def test_sealed_repeat_idempotent_and_atomic_with_active_stock_lease(self):
        from dataclasses import replace
        from .capture_question_research import PreparedProcessing
        from .native_assertion_check import review_claimed_repeat
        from .processing_provenance import repeat_sources
        from .queue import LeaseLost
        from .storage import MemoryStore
        from .thought_worker import ThoughtWorker
        from .thought_store import ThoughtConflict
        with MemoryStore(':memory:') as db:
            svc,prior,research=self.prepared(db)
            basis,=research.assertion[2]
            origin={'event_id':basis['event_id'],'scope':'own','kind':'source_interpretation'}
            worker=ThoughtWorker(svc.queue,svc.engine,processing_session_ids=('scope-thread',))
            claim=worker._claim_source(event_id=basis['event_id'])
            self.assertIsNotNone(claim)
            pins=research.envelope()
            peer=Peer()
            stats=dict(operations=[],turn_ids={'reviewer-fixture':[]},tool_results=[])
            session=NativeSession(peer,'reviewer-fixture',stats,'reviewer',external=True)
            cycle=FrozenApplicationCycle(None,None)
            cycle._envelope=pins
            proposal=dict(action='repeat',candidate=1,causes=[0])
            with patch.object(cycle,'_review_session',return_value=session):
                approval=review_claimed_repeat(cycle,pins,research,proposal,svc.queue,claim)
            self.assertIsNotNone(approval)
            plan=PreparedProcessing(research,origin,reused=prior,repeated_sources=(basis,))
            with self.assertRaisesRegex(ModelError,'does not bind publication'):
                with db.transaction(write=True):
                    svc.thoughts.publish('uncommitted sibling',origin=prior.origin,bases=prior.bases,
                                         metadata=prior.metadata)
                    replace(plan,origin={**origin,'scope':'outside'}).commit(_repeat_approval=approval)
            self.assertEqual(len(svc.thoughts.list_thoughts()),1)
            self.assertEqual(repeat_sources(svc.thoughts,prior.id),())
            with patch.object(svc.queue,'_time',return_value='9999-12-31T00:00:00+00:00'):
                with self.assertRaises(LeaseLost):
                    plan.commit(_repeat_approval=approval)
            self.assertEqual(repeat_sources(svc.thoughts,prior.id),())
            self.assertEqual(plan.commit(_repeat_approval=approval),prior)
            self.assertEqual(plan.commit(_repeat_approval=approval),prior)
            self.assertEqual(len(repeat_sources(svc.thoughts,prior.id)),1)
            self.assertEqual(len(svc.thoughts.list_thoughts()),1)
            svc.thoughts.publish('The crate arrived sealed.',origin=prior.origin,bases=prior.bases,
                                 metadata=prior.metadata,thought_id=prior.id,expected_version=prior.version)
            with self.assertRaises(ThoughtConflict):
                plan.commit(_repeat_approval=approval)
            self.assertEqual(svc.thoughts.get(prior.id).version,2)
            self.assertEqual(len(repeat_sources(svc.thoughts,prior.id,prior.version)),1)
