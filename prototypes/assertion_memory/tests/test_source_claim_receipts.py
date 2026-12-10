"""Same-turn structural receipt for new primary-source assertions."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest

from ..frozen_application_cycle import FrozenApplicationCycle
from ..frozen_source_envelope import FrozenSourceEnvelope


class SourceClaimsReceipt(unittest.TestCase):
    def test_context_may_bind_referent_but_cannot_supply_its_own_claim(self):
        primary='The same team recorded a later result.'
        old='Team Northern announced its first result yesterday.'
        current='Team Northern recorded a later result.'
        envelope=FrozenSourceEnvelope.bind('fixture',[('turn',[
            {'role':'source','fragments':[{'option':0,'text':primary}]},
            {'role':'context','fragments':[{'option':1,'text':old}]}])])
        first=dict(output_quote=current,primary_option=0,primary_quote=primary,context_options=[1])
        for name,body,claims,valid in (
                ('resolved referent',current,[first],True),
                ('old claim from context',current+' '+old,[first,dict(output_quote=old,
                    primary_option=1,primary_quote=old,context_options=[])],False),
                ('inner clause carried by context',current[:-1]+', after its first result yesterday.',
                 [dict(first,output_quote=current[:-1]),dict(output_quote='after its first result yesterday.',
                    primary_option=1,primary_quote='its first result yesterday.',context_options=[])],False),
                ('unbound old suffix',current+' '+old,[first],False),
                ('no coverage at all',current,[],False),
                ('duplicate span',current,[first,first],False),
                ('nonliteral primary quote',current,[dict(first,primary_quote='A later result from the same team.')],False),
                ('foreign context option',current,[dict(first,context_options=[2])],False),
        ):
            with self.subTest(name=name):
                draft=dict(text=body,question=None,support_fragments=[0,1])
                calls=[]
                def reviewer(request,*,tools,dispatch):
                    calls.append(request)
                    return dict(accepted=[0],objections=[],source_claims=[dict(slot=0,claims=claims)])
                with FrozenApplicationCycle(lambda:nullcontext(SimpleNamespace(turn=lambda *_,**__:None)),
                                            lambda:nullcontext(SimpleNamespace(turn=reviewer))) as cycle:
                    cycle.construct(envelope)
                    if valid:self.assertEqual(cycle.verify(envelope,[(0,draft)],allow_non_durable=True),[])
                    else:
                        rejected, = cycle.verify(envelope,[(0,draft)],allow_non_durable=True)
                        self.assertEqual((rejected.slot,rejected.option,rejected.reason),(0,0,'scope_mismatch'))
                self.assertEqual(len(calls),1)
                self.assertTrue(calls[0]['requires_source_claims'])

    def test_ordinary_source_objection_stays_repairable_without_positive_receipt(self):
        from ..frozen_source_envelope import FrozenObjection
        env=FrozenSourceEnvelope.bind('fixture',[('turn',[
            {'role':'source','fragments':[{'option':0,'text':'The current record establishes a new value.'}]}])])
        calls=[]
        def reviewer(request,*,tools,dispatch):
            calls.append(request)
            return {'accepted':[],'objections':[{'slot':0,'option':0,'reason':'scope_mismatch',
                        'repair_hint':'Retain only the asserted change.'}],'source_claims':[]}
        with FrozenApplicationCycle(lambda:nullcontext(SimpleNamespace(turn=lambda *_,**__:None)),
                                    lambda:nullcontext(SimpleNamespace(turn=reviewer))) as cycle:
            cycle.construct(env)
            got=cycle.verify(env,[(0,{'text':'The draft.','support_fragments':[0]})],allow_non_durable=True)
        self.assertEqual(got,[FrozenObjection(0,0,'scope_mismatch','Retain only the asserted change.')])
        self.assertEqual(len(calls),1)

    def test_native_per_slot_repair_preserves_valid_sibling_and_never_approves_invalid(self):
        from ..frozen_single_source import FrozenSingleSource
        from ..thought_support import prepare_support

        primary = 'The room opened. The counter changed.'
        records = [{'role':'source','text':primary}]
        catalog = prepare_support(records, [{'event_id':'fixture-event'}])
        env = FrozenSourceEnvelope.bind('fixture',[('raw', catalog.wire)])
        one = {'text':'The room opened.', 'question':None, 'support_fragments':[0]}
        two = {'text':'The counter changed.', 'question':None, 'support_fragments':[1]}
        def receipt(slot,draft):
            return dict(slot=slot,claims=[dict(output_quote=draft['text'],primary_option=slot,
                primary_quote=draft['text'],context_options=[])])

        from ..thought_engine import SourceDraftRepairPending
        for missing, exhaust in ((True,False),(False,False),(False,True)):
            with self.subTest(missing=missing, exhaust=exhaust):
                ops=[]
                def generate(request, **_):
                    ops.append(request['operation'])
                    if request['operation']=='repair':
                        self.assertEqual([x['slot'] for x in request['objections']],[1])
                        return {'1':{'thoughts':[two], 'needs_detail':None}}
                    return {'thoughts':[one,two], 'needs_detail':None}
                def verify(request, **_):
                    ops.append(request['operation'])
                    if request['operation']=='source_coverage':
                        return {'omissions':[]}
                    if ops.count('verify')==1:
                        malformed=[dict(slot=1,claims=[])] if not missing else []
                        return dict(accepted=[0,1],objections=[],source_claims=[receipt(0,one),*malformed])
                    return dict(accepted=[1],objections=[],source_claims=[] if exhaust else [receipt(1,two)])
                engine=SimpleNamespace(_bind_constructed_drafts=lambda drafts,*_,**__: (drafts,None))
                with FrozenApplicationCycle(lambda:nullcontext(SimpleNamespace(turn=generate)),
                                            lambda:nullcontext(SimpleNamespace(turn=verify))) as cycle:
                    body=cycle.construct(env)
                    adapter=FrozenSingleSource(engine,None)
                    if exhaust:
                        with self.assertRaises(SourceDraftRepairPending) as pending:
                            adapter.review(cycle,env,catalog,body,allow_non_durable=True)
                        self.assertEqual([d['text'] for d in pending.exception.accepted],[one['text']])
                        self.assertEqual([r['slot'] for r in pending.exception.feedback],[1])
                    else:
                        got=adapter.review(cycle,env,catalog,body,allow_non_durable=True)
                        self.assertEqual([d['text'] for d in got],[one['text'],two['text']])
                self.assertEqual(ops.count('repair'),3 if exhaust else 1)
                self.assertEqual(ops.count('verify'),4 if exhaust else 2)
