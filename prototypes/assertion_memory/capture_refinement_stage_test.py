"""Provider-free proof of optional history construct/verify/coverage stages."""
from contextlib import contextmanager
import json
from unittest import TestCase

from .capture_semantic_controls_test import complete, session
from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_single_source import FrozenSingleSource
from .native_checked_main_wire_test import Peer
from .tests.test_source_window import Raw, TraceEngine, body, draft


class RefinementStageTests(TestCase):
    def test_stage_matrix(self):
        for mode in ('approval', 'checker_no', 'not_durable', 'joint_preserved', 'main_untyped', 'pair_no', 'pair_unknown', 'extra_grounds', 'ordinary_omission'):
            with self.subTest(mode=mode):
                self._run(mode)

    def _run(self, mode):
        first=Raw('early','The workshop kettle holds two liters.')
        second=Raw('later','Correction: the workshop kettle holds three liters.')
        third=Raw('unrelated','The workshop has a blue door.')
        early='The speaker originally reported the workshop kettle held two liters.'
        later='The workshop kettle holds three liters.'
        original=(later,[0,1])
        ledger=[]
        stages=[]
        class Scripted(Peer):
            def events(self):
                q=self.req
                op=q['operation']
                if op=='construct':
                    result=body(draft(later,0,1),draft(third.prompt,2))
                    result['comparison_refs']=[dict(target_fragment=1,earlier_fragment=0)]
                elif op=='repair_structure':
                    self.assert_pair(q['ordered_primary_comparison'])
                    supplied,=q['rejected_body']['thoughts']
                    if (supplied['text'],supplied['support_fragments'])!=original:
                        raise AssertionError(supplied)
                    result=(q['rejected_body'] | dict(history_disposition='keep') if mode=='joint_preserved' else
                            body(draft(early,0),draft(later,*(0,1) if mode=='extra_grounds' else (1,))))
                    if mode not in ('main_untyped','joint_preserved'):
                        result['history_disposition']='refinement'
                elif op=='verify':
                    offered=q['offered']
                    result=dict(accepted=[slot for slot,_ in offered],objections=[])
                    if 'historical_report' in q:
                        earlier_slot=q['historical_report']['slot']
                        if mode!='pair_unknown':
                            result['refinement_accepted']=mode not in ('pair_no','ordinary_omission')
                        if mode in ('checker_no','not_durable'):
                            result['accepted'].remove(earlier_slot)
                            result['objections'].append(dict(slot=earlier_slot,option=0,
                                reason='not_durable' if mode=='not_durable' else 'unsupported_claim',
                                repair_hint='Synthetic rejection of earlier candidate.'))
                elif op=='source_coverage':
                    if 'history_review' in q:
                        raise AssertionError(q)
                    if mode!='approval':
                        _,retained=q['accepted'][0]
                        if (retained['text'],retained['support_fragments'])!=original:
                            raise AssertionError(retained)
                    if mode=='ordinary_omission' and not any(
                        x['support_fragments']==[0] for _,x in q['accepted']):
                        result=dict(omissions=[dict(option=0,hint='Consider this source on its own.')])
                    else:
                        result=dict(omissions=[])
                elif op=='source_coverage_repair':
                    if 'historical_options' in q or 'ordered_primary_comparison' in q:
                        raise AssertionError(q)
                    result=body(draft(early,0))
                else:
                    raise AssertionError(op)
                stages.append(op)
                yield from complete(self,result)

            @staticmethod
            def assert_pair(pair):
                if pair!=dict(earlier_option=0,later_option=1):
                    raise AssertionError(pair)
        @contextmanager
        def opened():
            with FrozenApplicationCycle(lambda:session(Scripted('generator',ledger)),
                                        lambda:session(Scripted('reviewer',ledger))) as cycle:
                yield cycle

        hints={}
        out=FrozenSingleSource(TraceEngine(),opened).extract_sources(
            (first,second,third),(),arm_dispatch=lambda _:None,comparison_hints=hints)
        self.assertEqual(set(hints),{'later'} if mode=='approval' else set())
        fixed=['construct','verify','repair_structure']
        if mode not in ('joint_preserved','main_untyped','extra_grounds'):
            fixed+=['verify']
        fixed+=['source_coverage']
        if mode=='ordinary_omission':
            fixed+=['source_coverage_repair','verify','source_coverage']
        self.assertEqual(stages,fixed)
        def compact(which):
            return [(thought['text'],[b['event_id'] for b in bases]) for thought,bases in out[which]]
        self.assertEqual(compact('unrelated'),[(third.prompt,['unrelated'])])
        self.assertEqual(compact('early'),([(early,['early'])] if mode in ('approval','ordinary_omission') else []))
        self.assertEqual(compact('later'),[(later,['later'] if mode=='approval' else ['early','later'])])
