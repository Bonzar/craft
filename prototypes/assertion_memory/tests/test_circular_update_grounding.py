"""Real-store regression for an exact version DAG that poisons current support."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from prototypes.assertion_memory.capture_question_research import _prepare_processing
from prototypes.assertion_memory.mcp_server import ServiceConfig
from prototypes.assertion_memory.model import ModelError
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_engine import ThoughtEngine
from prototypes.assertion_memory.thought_selection import ThoughtSelection
from prototypes.assertion_memory.thought_store import ThoughtConflict


class CircularUpdateGrounding(TestCase):
    def setUp(self):
        tmp=self.enterContext(TemporaryDirectory())
        path=str(Path(tmp)/'synthetic.sqlite3')
        self.db=self.enterContext(MemoryStore(path))
        self.service=ServiceConfig(db=path,provider='none').service(self.db)
        self.store=self.service.thoughts
        self.engine=self.service.engine
        self.old=self._raw('first','Старый план — керамика.',1)
        self.change=self._raw('next','Новый план — живопись.',2)
        self.a1=self._card('План: керамика.','Какой план?',(self.old,))
        self.a2=self._card('План: урок керамики.','Какой план?',(self.old,self._pin(self.a1)),old=self.a1)
        self.b=self._card('Керамический урок подтверждён планом.','Какой урок?',(self._pin(self.a2),))

    def _raw(self, key, text, n):
        return {'event_id':self.service.capture_message('synthetic',key,'user','user',text,n,
                    'fixture://cycle/'+key)['event']['id']}

    @staticmethod
    def _pin(row):
        return {'thought_id':row.id,'version':row.version}

    def _card(self,text,question,bases,*,old=None,metadata=None):
        return self.store.publish(text,question=question,bases=bases,origin={'kind':'inference'},
            metadata={'verification':'accepted',**(metadata or {})},
            thought_id=old.id if old else None,expected_version=old.version if old else None)

    def _prepare(self,basis,*,keep_cycle=False):
        here=self
        calls=[]
        selection=ThoughtSelection(self.store,agent_bound=True,current_only=True,
                                   lexical_retrieval=self.engine.retrieval)
        engine=ThoughtEngine(selection,self.engine.model,self.engine.candidates,retrieval=self.engine.retrieval)

        class Cycle:
            def research(inner,research):
                for row in (here.a2,basis):
                    research.thought_ids.add(row.id)
                    assert research.read({'action':'thought','id':row.id})
                raw_packet=here.engine._raw_packet(here.change['event_id'])
                assert raw_packet
                research.offer(raw_packet)
                cat=research.catalog()
                inner.circular=[f.option for f in cat.fragments if cat.bases[f.record_index].get('thought_id')==basis.id]
                inner.raw=[f.option for f in cat.fragments if cat.bases[f.record_index].get('event_id')==here.change['event_id']][:1]
                inner.history=[f.option for f in cat.fragments if cat.bases[f.record_index].get('thought_id')==here.a2.id][:1]
                assert inner.circular and inner.raw and inner.history
                return {**inner.proposal(inner.circular+inner.raw+inner.history), 'target_id':here.a2.id}, research.envelope()

            @staticmethod
            def proposal(options):
                return {'thoughts':[{'text':'План теперь: живопись.','question':None,
                                     'support_fragments':options}],'needs_detail':None}

            def verify(inner,envelope,offered,**_):
                calls.append('independent_review')
                return ()

            def verify_target(inner,envelope,question,target,proposal,**_):
                calls.append('verify_same_target')
                return 'same'

            def repair(inner,digest,objections):
                calls.append('repair')
                here.assertEqual(len(objections),1)
                here.assertIn(objections[0].option,inner.circular)
                selected=inner.raw+inner.history+(inner.circular if keep_cycle else [])
                return {0:inner.proposal(selected)}

        @contextmanager
        def factory():
            yield Cycle()

        p=_prepare_processing(engine,self.a2.question,factory)
        return p,calls

    def test_cyclic_current_dependency_is_repaired_then_independently_reviewed(self):
        self.assertTrue(self.engine._fresh(self.a2))
        self.assertTrue(self.engine._fresh(self.b))
        prepared,calls=self._prepare(self.b)
        result=prepared.commit()
        self.assertEqual((result.id,result.version),(self.a2.id,self.a2.version+1))
        self.assertTrue(self.engine._fresh(result),'write created a cycle in current projected support')
        self.assertEqual(calls,['independent_review','verify_same_target','repair',
                                'independent_review','verify_same_target'])
        self.assertTrue(any(ref.get('event_id')==self.change['event_id'] for ref in result.bases))
        self.assertIn(self._pin(self.a2), [{k:b[k] for k in ('thought_id','version')}
                                            for b in result.bases if 'thought_id' in b])
        self.assertNotIn(self.b.id,{ref.get('thought_id') for ref in result.bases})
        self.assertTrue(self.engine._fresh(result))
        self.assertEqual(self.store.get(self.a2.id,self.a2.version),self.a2)
        self.assertEqual(self.store.get(self.b.id),self.b)

    def test_still_circular_after_independent_review_never_writes(self):
        with self.assertRaisesRegex(ModelError,'Circular support remains'):
            self._prepare(self.b,keep_cycle=True)
        self.assertEqual(self.store.get(self.a2.id),self.a2)

    def test_ordinary_dag_current_independent_basis_is_preserved(self):
        independent=self._card('Независимое уточнение.','Что произошло?',(self.old,))
        prepared,calls=self._prepare(independent)
        self.assertNotIn('repair',calls)
        result=prepared.commit()
        self.assertIn(independent.id,{ref.get('thought_id') for ref in result.bases})
        self.assertTrue(self.engine._fresh(result))

    def test_atomic_guard_notices_changed_transitive_current_path(self):
        x=self._card('Независимое уточнение.','Что произошло?',(self.old,))
        b=self._card('Следствие уточнения.','Какое следствие?',(self._pin(x),))
        prepared,calls=self._prepare(b)
        self.assertNotIn('repair',calls)
        self._card(x.text,x.question,(self.old,self._pin(self.a2)),old=x,
                   metadata={'meaning_version':x.version})
        with self.assertRaisesRegex(ThoughtConflict,'depend on the target'):
            prepared.commit()
        self.assertEqual(self.store.get(self.a2.id),self.a2)

    def test_explicit_historical_and_prior_self_are_not_current_circular_edges(self):
        from prototypes.assertion_memory.processing_dependencies import circular_current_bases
        self._card('Раньше речь шла о керамике.',self.b.question,(self.old,),old=self.b)
        self.assertFalse(circular_current_bases(self.store,self.a2,
            [self._pin(self.b),self._pin(self.a2),self.change]))

    def test_current_basis_with_its_own_material_ignores_old_self_lineage(self):
        from prototypes.assertion_memory.processing_dependencies import circular_current_bases
        current=self._card('Независимое текущее свидетельство.',self.b.question,
                           (self._pin(self.b),self.old),old=self.b)
        self.assertFalse(circular_current_bases(self.store,self.a2,[self._pin(current)]))

    def test_current_basis_with_only_self_lineage_inherits_its_support(self):
        from prototypes.assertion_memory.processing_dependencies import circular_current_bases
        current=self._card('Тот же вывод без отдельного свидетельства.',self.b.question,
                           (self._pin(self.b),),old=self.b)
        self.assertEqual(circular_current_bases(self.store,self.a2,[self._pin(current)]),
                         {(current.id,current.version)})
