"""The second native verifier retains the admitted first assertion's scope."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest

from ..capture_question_research import prepare_assertion
from ..frozen_application_cycle import FrozenApplicationCycle
from ..frozen_single_source import FrozenSingleSource
from ..queue import CaptureQueue
from ..storage import MemoryStore
from ..thought_service import ThoughtService


class NativeAssertionBoundary(unittest.TestCase):
    def test_existing_clock_to_both_native_stages_and_final_repair_without_extra_request(self):
        self._source_case(contaminated=True)

    def test_clean_new_publication_uses_same_two_second_stage_calls(self):
        self._source_case(contaminated=False)

    def _source_case(self, *, contaminated):
        with MemoryStore(':memory:') as db:
            service=ThoughtService(db)
            queue=CaptureQueue(db)
            old='Зоя отметила в журнале «Роса», что синий индикатор погас утром.'
            raw='Зоя сказала, что зелёный индикатор в том же журнале погас позавчера вечером, если показания верны.'
            verified='По словам Зои, зелёный индикатор погас вечером 20 ноября 2026 года, если показания верны.'
            polluted=verified+' В журнале она также отмечала, что синий индикатор погас.'
            stamp='2026-11-21T21:15:00Z'
            stored_stamp='2026-11-21T21:15:00.000000+00:00'
            zone='Europe/Moscow'
            typed=dict(date='2026-11-20',time=None,timezone=zone,part_of_day='evening')
            wire_time=dict(basis_option=0,anchor='stated',local_date=typed['date'],
                           local_time=None,timezone=None,part_of_day='evening')
            queue.capture_event('fixture','a',old,source='urn:old',scope='fixture',position=1,
                                actor='fixture-zoya-user',metadata={'role':'user'})
            event=queue.capture_event('fixture','b',raw,source='urn:primary',scope='fixture',position=2,
                actor='fixture-zoya-user',metadata={'role':'user','timezone':zone,'source_message_at':stamp,
                    'source_message_clock_basis':{'kind':'producer','field':'sent_at','value':stamp,
                                                  'source':'urn:primary'}})
            calls, journal=[],[]
            service.engine._emit=lambda name,**payload:journal.append((name,payload))
            def returned(text,options,with_time=False):
                draft=dict(text=text,question=None,support_fragments=options)
                if with_time:draft['event_time']=wire_time
                return dict(thoughts=[draft],needs_detail=None)

            def first_generate(req, **_):
                calls.append(('first',req['operation']))
                records=[r for rows in req['snapshot']['slots'].values() for r in rows]
                source=next(r for r in records if r['role']=='source')
                self.assertEqual((source['origin']['source_message_at'],source['origin']['timezone']),(stored_stamp,zone))
                self.assertEqual(source['fragments'][0]['text'],raw)
                return returned(verified,[0],True)

            def first_verify(req, **_):
                calls.append(('first',req['operation']))
                if req['operation']=='source_coverage':
                    return dict(omissions=[])
                self.assertEqual(req['code_validation']['event_times'][0]['effective'],typed)
                return dict(accepted=[0],objections=[],source_claims=[dict(slot=0,claims=[dict(
                    output_quote=verified,primary_option=0,primary_quote=raw,context_options=[])])])

            def factory(stage_generate,stage_verify):
                return FrozenApplicationCycle(lambda:nullcontext(SimpleNamespace(turn=stage_generate)),
                                              lambda:nullcontext(SimpleNamespace(turn=stage_verify)))
            initial=FrozenSingleSource(service.engine,lambda:factory(first_generate,first_verify))
            verified_pair,=initial.extract(event, [], arm_dispatch=lambda _: None)
            self.assertEqual(verified_pair[0]['event_time'],typed)

            selected=[]
            def second_generate(req, **_):
                calls.append(('second',req['operation']))
                if req['operation']=='repair':
                    self.assertEqual(req['objections'][0]['reason'],'scope_mismatch')
                    return {'0':returned(verified,selected)}
                rows=req['dialogue_context']
                trigger=next(r for r in rows if r.get('dialogue_context')=='trigger')
                self.assertEqual((trigger['origin']['source_message_at'],trigger['origin']['timezone']),(stored_stamp,zone))
                self.assertEqual(trigger['fragments'][0]['text'],raw)
                self.assertEqual(req['assertion'],verified)
                selected.append(next(r for r in rows if r.get('role')=='source')['fragments'][0]['option'])
                self.assertTrue(any(r.get('dialogue_context')=='preceding' for r in rows))
                return returned(polluted if contaminated else verified,selected)

            def second_verify(req, **_):
                calls.append(('second',req['operation']))
                draft=req['offered'][0][1]
                if 'factual boundary for this new publication' in req['instruction']:
                    self.assertEqual(req['code_validation']['verified_assertion_event_time'],typed)
                    frame=[r for rows in req['snapshot']['slots'].values() for r in rows
                           if r.get('role')=='verified_assertion']
                    self.assertEqual([r['text'] for r in frame],[verified])
                    if draft['text']==polluted:
                        return dict(accepted=[],objections=[dict(slot=0,option=selected[0],
                            reason='scope_mismatch',repair_hint='Remove unrelated earlier assertion.')])
                return dict(accepted=[0],objections=[])

            actual=prepare_assertion(service.engine,event,verified_pair,
                                     lambda:factory(second_generate,second_verify)).commit()
            self.assertEqual((actual.text,actual.metadata['event_time']),(verified,typed))
            self.assertEqual((actual.origin['actor'],actual.origin['role'],actual.origin['source']),
                             ('fixture-zoya-user','user','urn:primary'))
            self.assertEqual(queue.get_event(event.id).prompt,raw)
            self.assertTrue(any(b.get('event_id')==event.id and b.get('meaning')==raw for b in actual.bases))
            self.assertEqual([n for who,n in calls if who=='first'],['construct','verify','source_coverage'])
            second_turns=['research','verify']
            if contaminated:second_turns.extend(['repair','verify'])
            self.assertEqual([n for who,n in calls if who=='second'],second_turns)
            diagnosis=('capture_new_assertion_review_repair',{'reasons':['scope_mismatch']})
            (self.assertIn if contaminated else self.assertNotIn)(diagnosis,journal)
