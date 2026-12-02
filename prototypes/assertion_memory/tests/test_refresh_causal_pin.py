from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from prototypes.assertion_memory.frozen_source_envelope import FrozenObjection
from prototypes.assertion_memory.mcp_server import ServiceConfig
from prototypes.assertion_memory.processing_refresh import refresh_in_common_processing
from prototypes.assertion_memory.storage import MemoryStore


def draft(text, options):
    return {'thoughts':[{'text':text,'question':None,'support_fragments':options}],'needs_detail':None}


class RefreshCausalPinTest(TestCase):
    def setUp(self):
        fixture=self.enterContext(TemporaryDirectory())
        path=str(Path(fixture)/'synthetic.sqlite3')
        self.store=self.enterContext(MemoryStore(path))
        self.service=ServiceConfig(db=path,provider='none').service(self.store)
        self.engine=self.service.engine
        self.thoughts=self.service.thoughts
        self.original=self._raw('plan','В четверг иду на керамику в студию Север.',0)
        self.cancel=self._raw('cancel','Отмена, на керамику в студию Север не иду.',1)
        self.plan=self._card('План: керамика в студии Север.','Какой план?',(self.original,))
        self.venue=self._card('Пользователь пойдёт в студию Север.','В какую студию?',(self._pin(self.plan),))
        self.studio=self._card('Север — студия, куда пользователь собирается на керамику.',
                               'Что такое Север?',(self._pin(self.venue),))

    def _raw(self,key,text,n):
        return {'event_id':self.service.capture_message('synthetic',key,'user','user',text,n,
                    'fixture://refresh/'+key)['event']['id']}

    def _pin(self,thought):
        return {'thought_id':thought.id,'version':thought.version}

    def _card(self,text,question,bases,old=None):
        return self.thoughts.publish(text,question=question,origin={'kind':'inference'},bases=list(bases),
            metadata={'verification':'accepted'},thought_id=old.id if old else None,
            expected_version=old.version if old else None)

    def revise_predecessors(self):
        plan=self._card('План на керамику в студии Север отменён.',self.plan.question,
                        (self._pin(self.plan),self.original,self.cancel),old=self.plan)
        self.assertFalse(self.engine._fresh(self.venue))
        return self._card('Пользователь отменил поход в студию Север.',self.venue.question,
                          (self._pin(self.venue),self._pin(plan),self.original),old=self.venue)

    def test_exact_three_card_cascade_keeps_current_version_not_the_old_raw_claim(self):
        new_venue=self.revise_predecessors()
        self.assertTrue(self.engine._fresh(new_venue))
        self.assertEqual(self.thoughts.get(self.venue.id,1),self.venue)
        calls=[]
        engine=self.engine

        class Cycle:
            def research(self,research):
                calls.append('research')
                material=next(row for row in research.initial_context if row.get('refresh_causal_update'))
                self.option=material['fragments'][0]['option']
                # This fake intentionally writes the stale wording despite the
                # current change being visible, as happened on live TEST.
                return draft('Студия Север, куда пользователь собирается.',[self.option]),object()

            def verify(self,envelope,offered,*,refresh_causal_options):
                calls.append('verify')
                slot,entry=offered[0]
                assert self.option in refresh_causal_options and self.option in entry['support_fragments']
                if 'собирается' in entry['text']:
                    return (FrozenObjection(slot,self.option,'scope_mismatch','Поход отменён.'),)
                return ()

            def repair(self,digest,objections):
                calls.append('repair')
                return {objections[0].slot:draft('Север — студия; поход на керамику отменён.',[self.option])}

            def verify_target(self,_envelope,_question,_target,_current,*,reuse=False):
                return 'different' if reuse else 'same'

        @contextmanager
        def factory():
            cycle=Cycle()
            original=cycle.research
            def wrapped(research):
                result,envelope=original(research)
                from types import SimpleNamespace
                return result,SimpleNamespace(digest='synthetic-repair')
            cycle.research=wrapped
            yield cycle

        result=refresh_in_common_processing(engine,self.studio,factory)
        self.assertEqual(calls,['research','verify','repair','verify'])
        self.assertEqual((result.id,result.version),(self.studio.id,2))
        self.assertIn('отменён',result.text)
        self.assertNotIn('собирается',result.text)
        self.assertIn(self._pin(new_venue),
                      [{k:b[k] for k in ('thought_id','version')} for b in result.bases if 'thought_id' in b])
        self.assertEqual(self.thoughts.get(self.studio.id,1),self.studio)

    def test_exact_changed_basis_survives_raw_only_model_output(self):
        studio=self._card(self.studio.text,self.studio.question,
                          (self._pin(self.studio), self._pin(self.venue),self.original),old=self.studio)
        new_venue=self.revise_predecessors()

        class Cycle:
            def research(self,research):
                raw=next(row for row in research.initial_context
                         if not row.get('refresh_causal_update'))
                selected=raw['fragments'][0]['option']
                return draft('Студия Север; поход на керамику отменён.',[selected]),object()

            def verify(self,envelope,offered,*,refresh_causal_options):
                _,entry=offered[0]
                assert set(refresh_causal_options).intersection(entry['support_fragments'])
                return ()

            def verify_target(self,_envelope,_question,_target,_current,*,reuse=False):
                return 'different' if reuse else 'same'

        @contextmanager
        def factory():
            yield Cycle()

        result=refresh_in_common_processing(self.engine,studio,factory)
        verdict={(b["thought_id"],b["version"]) for b in result.bases if "thought_id" in b}
        self.assertIn((new_venue.id,new_venue.version),verdict)
        self.assertNotIn((self.venue.id,self.venue.version),verdict)
        self.assertTrue(self.engine._fresh(result))
