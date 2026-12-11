"""Real stock machine window: per-claim optional approvals have no native handoff."""
from contextlib import contextmanager
from unittest import TestCase
from unittest.mock import patch

from .capture_batch import run_next
from .model import ModelError
from .thought_processing import TracedThoughtWorker
from .thought_worker import ThoughtWorker
from .tests import test_capture_batch as stock_fixture
from .tests.test_source_window import Cycle,body,draft


class BatchRoleBoundary(TestCase):
    setUp=stock_fixture.CaptureBatchTest.setUp
    capture=stock_fixture.CaptureBatchTest.capture
    status=stock_fixture.CaptureBatchTest.status

    def test_private_worker_approval_is_not_forwarded_by_machine_window(self):
        rows=[row|{'position':i} for i,row in enumerate(self.messages)]
        ids=[receipt['event']['id'] for receipt in self.capture(rows)['receipts']]
        cycle=Cycle(body(draft(rows[0]['text'],0),
                        draft('The oven cooks bread, as a separate example from the kettle.',0,1)))
        attempts=[]
        original=ThoughtWorker._process_source_claim

        @contextmanager
        def runner(event_id):
            self.assertEqual(event_id,ids[0])
            yield cycle

        def observe(worker,claim,event,context,replay,*,resumed,_checked_create=None):
            attempts.append((event.id,_checked_create,worker.queue.store._writing))
            if event.id==ids[1]:
                # An approval-dependent fixture must be refused, never fall
                # back to unreviewed commit when the optional argument is absent.
                self.assertIsNone(_checked_create)
                self.assertEqual(worker.queue.get(ids[0]).status,'completed')
                self.assertTrue(any(t.origin.get('event_id')==ids[0]
                                    for t in worker.engine.thoughts.list_thoughts()))
                raise ModelError('checked batch-slot receipt has no native handoff')
            return original(worker,claim,event,context,replay,resumed=resumed)

        with (patch.object(TracedThoughtWorker,'_prepare_source_assertions',return_value=None),
              patch.object(ThoughtWorker,'_process_source_claim',observe)):
            self.assertTrue(run_next(self.config,self.store,lambda:False,capture_cycle=runner))
            self.assertFalse(run_next(self.config,self.store,lambda:False,capture_cycle=runner))
        self.assertIn(('verify',(0,1)),cycle.calls)
        self.assertEqual(attempts,[(ids[0],None,True),(ids[1],None,True)])
        self.assertEqual(self.status()[0],'blocked')
        self.assertEqual([self.service.queue.get(e).status for e in ids],['failed','failed'])
        self.assertEqual([self.service.queue.get(e).extracted_ids for e in ids],[[],[]])
        self.assertEqual([self.service.queue.get_event(e).prompt for e in ids],[r['text'] for r in rows])
        self.assertEqual(list(self.service.thoughts.list_thoughts()),[])
        self.assertEqual([r['event']['id'] for r in self.capture(rows)['receipts']],ids)

    def test_checked_window_create_and_external_repeat_are_one_stock_atomic_completion(self):
        from types import SimpleNamespace
        from .capture_question_research import PreparedProcessing,QuestionResearch
        from .frozen_application_cycle import FrozenApplicationCycle
        from .frozen_craft_runner import NativeSession
        from .native_assertion_check import (_WindowRepeatSlot,review_claimed_create,
                                              review_claimed_repeat,review_claimed_update)
        from .native_assertion_check_wire_test import Peer
        from .processing_provenance import repeat_sources
        from .thought_engine import ThoughtEngine
        from .thought_selection import ThoughtSelection

        mode=getattr(self,'_fixture_mode','valid')
        update=mode.startswith('update')
        original='The water in the kettle is boiling.' if update else 'Water boils.'
        raw=self.service.queue.capture_event(self.session,'prior',original,source='urn:fixture:prior',
                                             scope='own',actor='fiction-user')
        prior=self.service.thoughts.publish(raw.prompt,
            origin={'kind':'source_interpretation','event_id':raw.id,'scope':'own','session_id':self.session},
            metadata={'verification':'accepted'},
            bases=[dict(event_id=raw.id,span={'start':0,'end':len(raw.prompt)},meaning=raw.prompt)])
        facts=('Correction: the water in the kettle is cool.','The oven is hot.') if update else ('The oven is hot.','Water boils.')
        rows=[row|{'position':i+1,'actor_id':'fiction-user','role':'user','scope':'own','text':facts[i]}
              for i,row in enumerate(self.messages)]
        ids=[receipt['event']['id'] for receipt in self.capture(rows)['receipts']]
        original_init=TracedThoughtWorker.__init__
        original_process=ThoughtWorker._process_source_claim
        mutations=[]

        def issue(worker,event,bound,claim):
            _,draft_bases=bound[0]
            selected=ThoughtSelection(worker.engine.thoughts,scope=event.scope,session_id=event.session_id,
                           capture_bound=True,agent_bound=True,recorded_as_of=event.recorded_at,source_time=True)
            engine=ThoughtEngine(selected,worker.engine.model,worker.engine.candidates,retrieval=worker.engine.retrieval)
            research=QuestionResearch(engine,bound[0][0]['text'],
                                      assertion=(bound[0][0],tuple(draft_bases),tuple(draft_bases)))
            research.offer([({'role':'source','text':b['meaning']},b) for b in draft_bases])
            if not update or event.id==ids[0] or mode=='update_dependent_snapshot':
                research.thought_ids.add(prior.id)
                self.assertIsNotNone(research.read({'action':'thought','id':prior.id}))
            research.seal()
            envelope=research.envelope()
            peer=Peer()
            stats=dict(operations=[],turn_ids={'reviewer-fixture':[]},tool_results=[])
            reviewer=NativeSession(peer,'reviewer-fixture',stats,'reviewer',external=True)
            native=FrozenApplicationCycle(None,None)
            native._envelope=envelope
            with patch.object(native,'_review_session',return_value=reviewer):
                if update and event.id==ids[0]:
                    receipt=review_claimed_update(native,envelope,research,
                        dict(action='update',candidate=1,causes=[999] if mode=='update_unissued' else [0]),
                        worker.queue,claim)
                    if mode=='update_unissued':
                        self.assertIsNone(receipt)
                        self.assertEqual(peer.schema['properties']['verdict']['properties']['decision']['enum'],['no'])
                        self.assertEqual(peer.packet['proposal']['causes'],[])
                    return receipt
                if event.id==(ids[1] if update else ids[0]):
                    return review_claimed_create(native,envelope,research,
                        dict(action='new',candidate=None,causes=[0]),worker.queue,claim)
                repeat=review_claimed_repeat(native,envelope,research,
                        dict(action='repeat',candidate=1,causes=[0]),worker.queue,claim)
            self.assertIsNotNone(repeat)
            if mode=='wrong_slot':
                # Do not alter the approved lease; the native commit must reject
                # a planned span from another batch member.
                draft_bases=({**draft_bases[0],'event_id':ids[0]},)
            if mode=='sibling_origin':
                from dataclasses import replace
                target=replace(prior,origin={**prior.origin,'event_id':ids[0]})
            else:
                target=prior
            plan=PreparedProcessing(research,{'event_id':event.id,'scope':event.scope},
                                    reused=target,repeated_sources=tuple(draft_bases))
            return _WindowRepeatSlot(plan,repeat)

        def install(worker,*args,**kwargs):
            original_init(worker,*args,_checked_window_slot_factory=issue,**kwargs)

        def process(worker,claim,event,context,replay,**kwargs):
            if mode=='update_bad_sibling' and event.id==ids[1]:
                self.assertEqual(self.service.thoughts.get(prior.id).text,facts[0])
                with patch.object(worker.queue,'_time',return_value='9999-12-31T00:00:00+00:00'):
                    mutations.append(mode)
                    return original_process(worker,claim,event,context,replay,**kwargs)
            if mode=='update_wrong_scope' and event.id==ids[0]:
                from dataclasses import replace
                return original_process(worker,claim,replace(event,scope='outside'),context,replay,**kwargs)
            if mode=='update_stale' and event.id==ids[0]:
                self.service.thoughts.publish('Externally changed.',origin=prior.origin,bases=prior.bases,
                  metadata=prior.metadata,thought_id=prior.id,expected_version=prior.version)
                mutations.append(mode)
            if event.id==ids[1] and mode in ('stale','revoked'):
                self.assertTrue(any(t.origin.get('event_id')==ids[0]
                                    for t in worker.engine.thoughts.list_thoughts()))
                if mode=='stale':
                    self.service.thoughts.publish('Water is not boiling now.',origin=prior.origin,
                      bases=prior.bases,metadata=prior.metadata,thought_id=prior.id,expected_version=prior.version)
                    mutations.append(mode)
                if mode=='revoked':
                    with patch.object(worker.queue,'_time',return_value='9999-12-31T00:00:00+00:00'):
                        mutations.append(mode)
                        return original_process(worker,claim,event,context,replay,**kwargs)
            return original_process(worker,claim,event,context,replay,**kwargs)

        @contextmanager
        def runner(event_id):
            self.assertEqual(event_id,ids[0])
            yield Cycle(body(draft(rows[0]['text'],0),draft(rows[1]['text'],1)))

        with (patch.object(TracedThoughtWorker,'__init__',install),
              patch.object(ThoughtWorker,'_process_source_claim',process)):
            self.assertTrue(run_next(self.config,self.store,lambda:False,capture_cycle=runner))
            self.assertFalse(run_next(self.config,self.store,lambda:False,capture_cycle=runner))
        jobs=[self.service.queue.get(i) for i in ids]
        if mode=='update':
            self.assertEqual(self.status()[0],'completed')
            self.assertEqual([j.status for j in jobs],['completed','completed'])
            self.assertEqual(jobs[0].extracted_ids,[prior.id])
            current=self.service.thoughts.get(prior.id)
            self.assertEqual(current.version,prior.version+1)
            self.assertEqual(current.text,facts[0])
            self.assertEqual(current.origin,prior.origin)
            self.assertEqual({b.get('event_id') for b in current.bases if 'event_id' in b},{ids[0]})
            self.assertEqual({(b['thought_id'],b['version']) for b in current.bases if 'thought_id' in b},
                             {(prior.id,prior.version)})
            self.assertEqual(self.service.thoughts.get(prior.id,prior.version),prior)
            [created]=jobs[1].extracted_ids
            self.assertEqual(self.service.thoughts.get(created).text,facts[1])
            self.assertEqual(len(self.service.thoughts.list_thoughts()),2)
        elif mode=='valid':
            self.assertEqual(self.status()[0],'completed')
            self.assertEqual([j.status for j in jobs],['completed','completed'])
            [created]=jobs[0].extracted_ids
            self.assertEqual(self.service.thoughts.get(created).text,rows[0]['text'])
            self.assertEqual(jobs[1].extracted_ids,[prior.id])
            self.assertEqual(len(self.service.thoughts.list_thoughts()),2)
            self.assertEqual([x['event_id'] for x in repeat_sources(self.service.thoughts,prior.id)],[ids[1]])
        else:
            self.assertEqual(self.status()[0],'blocked')
            self.assertEqual([j.status for j in jobs],['failed','failed'])
            self.assertEqual([j.extracted_ids for j in jobs],[[],[]])
            self.assertEqual([t.id for t in self.service.thoughts.list_thoughts()],[prior.id])
            self.assertEqual(self.service.thoughts.get(prior.id).version,prior.version)
            self.assertEqual(repeat_sources(self.service.thoughts,prior.id),())
            if mode in ('stale','revoked','update_bad_sibling','update_stale'):self.assertEqual(mutations,[mode])
        self.assertEqual([r['event']['id'] for r in self.capture(rows)['receipts']],ids)


def _make_rollback_test(case):
    def test(self):
        self._fixture_mode=case
        self.test_checked_window_create_and_external_repeat_are_one_stock_atomic_completion()
    return test


for _case in ('stale','revoked','wrong_slot','sibling_origin','update','update_bad_sibling','update_wrong_scope','update_stale','update_unissued','update_dependent_snapshot'):
    setattr(BatchRoleBoundary,'test_checked_batch_rollback_'+_case,_make_rollback_test(_case))
