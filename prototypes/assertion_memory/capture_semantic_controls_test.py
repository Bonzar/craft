"""Provider-free negative controls for optional historical source coverage."""
from contextlib import contextmanager, nullcontext
import json
from unittest import TestCase

from . import capture_new_update_test
from .capture_batch import run_next
from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_craft_runner import NativeSession
from .frozen_single_source import FrozenSingleSource
from .model import ModelError
from .native_checked_main_wire_test import Peer
from .processing_provenance import repeat_sources
from .queue import LeaseLost
from .tests.test_source_window import Cycle, Raw, TraceEngine, body, draft


def complete(peer, result):
    yield 'turn/completed', {'threadId':peer.params['threadId'], 'turn':
        {'id':peer.id,'status':'completed','items':
            [{'id':'final','type':'agentMessage','phase':'final_answer','text':json.dumps(result)}]}}


def session(peer):
    return nullcontext(NativeSession(peer,peer.role,
        dict(operations=[],turn_ids={peer.role:[]},tool_results=[]),peer.role,external=True))


class SemanticNegativeControls(TestCase):
    def test_same_claim_in_next_native_batch_repeats_v1_even_when_update_is_offered(self):
        fixture=capture_new_update_test.LocalNewThenUpdate()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        text='The workshop kettle holds two liters.'
        repeat='Confirming: the workshop kettle still holds two liters.'
        calls=[]
        ids=[]
        for i,source in enumerate((text,repeat),1):
            fixture.batch_id=hex(i)[2:]*64
            row=fixture.messages[0]|dict(message_id='synthetic-repeat-'+str(i),position=i,
                 scope='own',actor_id='fiction-user',role='user',text=source,
                 delivery=fixture.messages[0]['delivery']|{'seq':i})
            ids.append(fixture.capture([row])['receipts'][0]['event']['id'])
            opened=[]
            class Extract(Cycle):
                def construct(self,envelope):
                    slots=json.loads(envelope.payload)['slots']
                    found,=[f['option'] for rs in slots.values() for r in rs if r['role']=='source'
                           for f in r['fragments'] if f['text'].strip()==source]
                    return body(draft(text,found))
            @contextmanager
            def cycle(event_id):
                if not opened:
                    opened.append(event_id)
                    yield Extract(body())
                    return
                with FrozenApplicationCycle(lambda:session(Peer('generator',calls)),
                                            lambda:session(Peer('reviewer',calls))) as c:
                    yield c
            self.assertTrue(run_next(fixture.config,fixture.store,lambda:False,capture_cycle=cycle,
                                     _native_checked_window=True))
            self.assertEqual(fixture.service.queue.get(ids[-1]).status,'completed')
        proposals=[(q,s) for role,q,s in calls if q['operation']=='assertion_choice_proposal']
        self.assertEqual(len(proposals),1)
        self.assertIn('update',proposals[0][1]['properties']['action']['enum'])
        self.assertEqual([q['proposal']['action'] for _,q,_ in calls if q['operation']=='assertion_choice_verdict'],
                         ['new','repeat'])
        head,=fixture.service.thoughts.list_thoughts()
        self.assertEqual((head.version,head.text),(1,text))
        self.assertIsNone(fixture.service.thoughts.get(head.id,2))
        self.assertEqual(head.origin['event_id'],ids[0])
        self.assertEqual([b['event_id'] for b in head.bases],[ids[0]])
        receipt,=repeat_sources(fixture.service.thoughts,head.id,1)
        self.assertEqual((receipt['event_id'],receipt['meaning']),(ids[1],repeat))
        self.assertEqual(receipt['span'],{'start':0,'end':len(repeat)})

    def test_joint_claim_remains_joint_both_together_and_split_even_with_comparison_hint(self):
        self._joint_claim(False)

    def test_invalid_comparison_hint_cannot_trigger_history_coverage(self):
        self._joint_claim(True)

    def test_malformed_optional_replacement_does_not_discard_verified_joint_draft(self):
        self._joint_claim(False, 'malformed')

    def test_checker_no_discards_entire_optional_pair_then_covers_original(self):
        self._joint_claim(False, 'checker_no')

    def test_unverified_optional_pair_discard_includes_not_durable(self):
        self._joint_claim(False, 'checker_drop')

    def test_provider_failure_during_optional_proposal_propagates(self):
        self._joint_claim(False, 'transport')

    def test_lease_loss_during_optional_proposal_propagates(self):
        self._joint_claim(False, 'lease')

    def test_provider_failure_during_optional_checker_review_propagates(self):
        self._joint_claim(False, 'checker_transport')

    def test_lease_loss_during_optional_checker_review_propagates(self):
        self._joint_claim(False, 'checker_lease')

    def test_malformed_checker_disposition_does_not_masquerade_as_semantic_no(self):
        self._joint_claim(False, 'bad_verdict')

    def test_pair_replaces_original_only_after_both_candidates_pass(self):
        earlier=Raw('earlier','The kettle was measured at two liters.')
        later=Raw('later','Correction: the kettle was measured at three liters.')
        ledger=[]
        class CorrectionPeer(Peer):
            def events(self):
                q=self.req
                op=q['operation']
                if op=='construct':
                    result=body(draft(later.prompt,1))
                    result['comparison_refs']=[dict(target_fragment=1,earlier_fragment=0)]
                elif op=='verify':
                    result=dict(accepted=[slot for slot,_ in q['offered']],objections=[])
                    if 'historical_report' in q:
                        result['refinement_accepted']=True
                elif op=='repair_structure':
                    assert [d['support_fragments'] for d in q['rejected_body']['thoughts']]==[[1]]
                    result=body(draft(earlier.prompt,0),draft(later.prompt,1)) | dict(history_disposition='refinement')
                elif op=='source_coverage':
                    assert [(slot,d['support_fragments']) for slot,d in q['accepted']]==[(1,[0]),(2,[1])]
                    assert 'history_review' not in q
                    result=dict(omissions=[])
                else:
                    raise AssertionError(op)
                yield from complete(self,result)
        @contextmanager
        def opened():
            with FrozenApplicationCycle(lambda:session(CorrectionPeer('generator',ledger)),
                                        lambda:session(CorrectionPeer('reviewer',ledger))) as c:
                yield c
        result=FrozenSingleSource(TraceEngine(),opened).extract_sources(
            [earlier,later],[],arm_dispatch=lambda _:None,comparison_hints={})
        self.assertEqual([q['operation'] for _,q,_ in ledger],[
            'construct','verify','repair_structure','verify','source_coverage'])
        for event in (earlier,later):
            (thought,bases),=result[event.id]
            self.assertEqual(thought['text'],event.prompt)
            self.assertEqual([b['event_id'] for b in bases],[event.id])

    def _joint_claim(self, invalid, mode='normal'):
        early=Raw('early','I left it in the blue box.')
        later=Raw('later','By it I meant the prototype.')
        claim='The prototype was left in the blue box.'
        ledger=[]
        def extract(events, context=()):
            class JointPeer(Peer):
                def events(self):
                    q=self.req
                    op=q['operation']
                    if op=='construct':
                        if len(events)==1 and events[0]==early:
                            result=body()
                        else:
                            slots=q['snapshot']['slots']
                            options={f['text'].strip():f['option'] for rows in slots.values()
                                     for row in rows for f in row['fragments']}
                            a,b=options[early.prompt],options[later.prompt]
                            result=body(draft(claim,a,b))
                            if len(events)==2:
                                result['comparison_refs']=[dict(target_fragment=b,earlier_fragment=b if invalid else a)]
                    elif op=='verify':
                        offered=q['offered']
                        if mode in ('checker_no','checker_drop','bad_verdict','checker_transport','checker_lease') and len(offered)==2:
                            (first,early_report),(second,later_report)=offered
                            assert early_report['support_fragments']==[0] and later_report['support_fragments']==[1]
                            if mode=='checker_transport':
                                raise ModelError('synthetic Checker transport failed')
                            if mode=='checker_lease':
                                raise LeaseLost('synthetic Checker lease revoked')
                            if mode=='bad_verdict':
                                result=dict(accepted=[first],objections=[],refinement_accepted=True)
                            else:
                                reason='not_durable' if mode=='checker_drop' else 'unsupported_claim'
                                result=dict(accepted=[first],refinement_accepted=True,objections=[dict(slot=second,option=1,
                                    reason=reason,repair_hint='This reference alone does not establish the location.')])
                        else:
                            result=dict(accepted=[slot for slot,_ in offered],objections=[])
                    elif op=='repair_structure':
                        assert len(events)==2 and not invalid
                        assert q['ordered_primary_comparison']==dict(earlier_option=0,later_option=1)
                        original=q['rejected_body']
                        assert original['needs_detail'] is None
                        joint,=original['thoughts']
                        assert (joint['text'],joint['support_fragments'])==(claim,[0,1])
                        if mode=='transport':
                            raise ModelError('synthetic ambiguous optional transport')
                        if mode=='lease':
                            raise LeaseLost('synthetic revoked optional lease')
                        if mode=='malformed':
                            result={'thoughts':None,'needs_detail':None,'history_disposition':'refinement'}
                        elif mode in ('checker_no','checker_drop','bad_verdict','checker_transport','checker_lease'):
                            result=body(draft('An unspecified thing was left in the blue box.',0),
                                        draft(claim,1)) | dict(history_disposition='refinement')
                        else:
                            result=original | dict(history_disposition='keep')
                    elif op=='source_coverage':
                        if len(events)==2 and mode in ('malformed','checker_no','checker_drop'):
                            # Must cover the original slot, not just the accepted half of a pair.
                            (slot,current),=q['accepted']
                            assert slot==0 and (current['text'],current['support_fragments'])==(claim,[0,1])
                        result=dict(omissions=[])
                    else:
                        raise AssertionError(op)
                    yield from complete(self,result)
            @contextmanager
            def opened():
                with FrozenApplicationCycle(lambda:session(JointPeer('generator',ledger)),
                                            lambda:session(JointPeer('reviewer',ledger))) as c:
                    yield c
            hints={}
            found=FrozenSingleSource(TraceEngine(),opened).extract_sources(
                events,context,arm_dispatch=lambda _:None,
                comparison_hints=hints if len(events)>1 else None)
            return found,hints
        if mode in ('transport','lease','bad_verdict','checker_transport','checker_lease'):
            exc=LeaseLost if mode in ('lease','checker_lease') else ModelError
            marker={'transport':'synthetic ambiguous optional transport',
                    'lease':'synthetic revoked optional lease',
                    'checker_transport':'synthetic Checker transport failed',
                    'checker_lease':'synthetic Checker lease revoked',
                    'bad_verdict':'must dispose each offered slot exactly once'}[mode]
            with self.assertRaisesRegex(exc,marker):
                extract([early,later])
            self.assertFalse(any(q['operation']=='source_coverage' for _,q,_ in ledger))
            return
        together,hints=extract([early,later])
        if invalid:
            self.assertEqual(list(hints.values()),['source_comparison_unavailable'])
        else:
            self.assertEqual(hints,{})
        self.assertEqual(together['early'],[])
        alone,_=extract([early])
        self.assertEqual(alone['early'],[])
        split,_=extract([later],[early])
        for actual in (together['later'],split['later']):
            (thought,bases),=actual
            self.assertEqual(thought,dict(text=claim,question=None))
            self.assertEqual([(b['event_id'],b['meaning']) for b in bases],
                             [('early',early.prompt),('later',later.prompt)])
        coverage=[q for _,q,_ in ledger if q['operation']=='source_coverage']
        offered=[q for q in coverage if 'history_review' in q]
        self.assertFalse(offered)
        reconcile=[q for _,q,_ in ledger if q['operation']=='repair_structure']
        self.assertEqual(len(reconcile), int(not invalid and
                         hasattr(FrozenApplicationCycle,'reconcile_report_history')))
        self.assertFalse(any(q['operation'] in ('repair','source_coverage_repair') for _,q,_ in ledger))
        if mode in ('checker_no','checker_drop'):
            second_reviews=[q for _,q,_ in ledger if q['operation']=='verify' and len(q['offered'])==2]
            self.assertEqual(len(second_reviews),1)
