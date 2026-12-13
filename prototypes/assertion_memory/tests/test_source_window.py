import json
from contextlib import contextmanager
from dataclasses import dataclass
from unittest import TestCase

from prototypes.assertion_memory.frozen_single_source import FrozenSingleSource
from prototypes.assertion_memory.frozen_source_envelope import FrozenObjection
from prototypes.assertion_memory.model import ModelError
from prototypes.assertion_memory.thought_engine import ThoughtEngine


@dataclass
class Raw:
    id: str
    prompt: str
    session_id: str = 'dialogue'
    scope: str = 'scope'


class TraceEngine:
    _bind_constructed_drafts = ThoughtEngine._bind_constructed_drafts

    def _source_packet(self, event, context=()):
        sources = [{'role':'source', 'text':event.prompt, 'origin':{'event_id':event.id}}]
        earlier = [{'role':'context', 'text':item.prompt} for item in context]
        return (event.prompt,event.id,{},sources+earlier,
                [{'event_id':item.id} for item in (event,*context)])

    def _resolve_support(self, draft, catalog):
        return catalog.resolve(draft['support_fragments'])


def draft(text, *support):
    return {'text':text,'question':None,'support_fragments':list(support)}


def body(*drafts):
    return {'thoughts':list(drafts),'needs_detail':None}


class Cycle:
    def __init__(self, original, *, missing=None, addition=None):
        self.original,self.missing,self.addition=original,missing,addition
        self.calls=[]

    def construct(self, envelope):
        self.snapshot=json.loads(envelope.payload)
        self.calls.append('construct')
        return self.original

    def verify(self, envelope, offered, **_):
        self.calls.append(('verify',tuple(slot for slot,_ in offered)))
        return ()

    def source_coverage(self, envelope, accepted, options):
        self.calls.append(('coverage',tuple(options)))
        return [self.missing] if self.missing and self.calls.count(('coverage',tuple(options)))==1 else []

    def add_source_meanings(self, envelope, gaps):
        self.calls.append(('add',tuple(gaps)))
        return self.addition


class SourceWindowTest(TestCase):
    def extract(self, cycle, sources, context=()):
        @contextmanager
        def admitted():
            yield cycle

        dispatched=[]
        result=FrozenSingleSource(TraceEngine(),admitted).extract_sources(
            sources, context, arm_dispatch=dispatched.append)
        self.assertEqual(len(dispatched),1)
        self.assertEqual(len(dispatched[0]),64)
        return result

    def test_one_window_sees_order_and_returns_cancellation_with_both_bases(self):
        cycle=Cycle(body(draft('На урок не идут.',0,1)))
        result=self.extract(cycle, [Raw('plan','Запиши урок на четверг.'),Raw('undo','Отмена.')])
        self.assertEqual(cycle.calls, ['construct',('verify',(0,)),('coverage',(0,1))])
        records=cycle.snapshot['slots']['plan']
        self.assertEqual([row['origin']['event_id'] for row in records],['plan','undo'])
        self.assertEqual(result['plan'],[])
        self.assertEqual([b['event_id'] for b in result['undo'][0][1]],['plan','undo'])

    def test_omission_returns_to_same_writer_and_does_not_rewrite_accepted_draft(self):
        gap={'option':1,'hint':'Сохранить замер.'}
        cycle=Cycle(body(draft('Кэш исключён.',0)),missing=gap,addition=body(draft('Замер 18 см.',1)))
        result=self.extract(cycle,[Raw('first','Без кэша тоже мигает.'),Raw('second','Измерил: 18 см.')])
        self.assertEqual(cycle.calls, ['construct',('verify',(0,)),('coverage',(0,1)),('add',(gap,)),
                                       ('verify',(1,)),('coverage',(0,1))])
        self.assertEqual(result['first'][0][0]['text'],'Кэш исключён.')
        self.assertEqual(result['second'][0][1][0]['event_id'],'second')

    def test_single_uses_same_coverage_before_publication_even_when_initial_draft_empty(self):
        gap={'option':0,'hint':'Сохранить замер.'}
        cycle=Cycle(body(),missing=gap,addition=body(draft('Замер 18 см.',0)))
        result=self.extract(cycle,[Raw('only','Измерил: 18 см.')])
        self.assertEqual(cycle.calls,['construct',('coverage',(0,)),('add',(gap,)),('verify',(0,)),('coverage',(0,))])
        self.assertEqual(len(result['only']),1)

    def test_invalid_repair_cannot_substitute_an_already_covered_fact(self):
        cycle=Cycle(body(draft('Кэш исключён.',0)),missing={'option':1,'hint':'Добавь замер'},
                    addition=body(draft('Кэш исключён.',0)))
        with self.assertRaisesRegex(ModelError,'did not cite'):
            self.extract(cycle,[Raw('first','Без кэша тоже мигает.'),Raw('second','Измерил: 18 см.')])

    def test_window_never_mixes_distinct_storage_scopes(self):
        with self.assertRaisesRegex(ModelError,'crosses'):
            self.extract(Cycle(body()),[Raw('x','один'),Raw('y','два',scope='outside')])


    def test_terminal_frozen_objection_retains_draft_only_for_its_utterance(self):
        disputed = draft('The loaf weighs 520 g.', 1)
        class Disagreement(Cycle):
            def verify(self, envelope, offered, **_):
                return tuple(FrozenObjection(slot,1,'unsupported_claim','Use the mass actually reported.')
                             for slot,row in offered if row['text']==disputed['text'])

            def repair(self, digest, objections):
                return {ref.slot:body(disputed) for ref in objections}

        @contextmanager
        def admitted():
            yield Disagreement(body(draft('The oven is hot.', 0), disputed))

        observations = []
        rows = FrozenSingleSource(TraceEngine(),admitted).extract_sources(
            [Raw('first','Oven is hot.'),Raw('second','I have not weighed the loaf.')], (),
            arm_dispatch=lambda _: None, observe_rejection=lambda event,obs: observations.append((event,obs)))
        self.assertEqual(rows['first'][0][0]['text'],'The oven is hot.')
        self.assertEqual(rows['second'],[])
        [(event,(lane,record,bases,reasons))] = observations
        self.assertEqual((event,lane,record['text'],reasons),
                         ('second','frozen_source',disputed['text'],('unsupported_claim',)))
        self.assertEqual(bases[0]['event_id'],'second')
