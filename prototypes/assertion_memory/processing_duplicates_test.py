from types import SimpleNamespace
from unittest import TestCase
from .processing_duplicates import Pair, PairReviewQueue, parse_candidates
from .storage import MemoryStore

class DuplicateCandidates(TestCase):
    def test_admission_deduplication_and_no_self_schedule(self):
        a = {'id':'a','version':1}
        b = {'id':'b','version':2}
        c = {'id':'not-admitted','version':1}
        opened = {'a':SimpleNamespace(**a), 'b':SimpleNamespace(**b)}
        self.assertEqual(parse_candidates([[a,b],[b,a],[a,a],[a,c],[a,dict(b,version=3)]],opened),
                         (Pair('a',1,'b',2),))
        self.assertEqual(parse_candidates([[a,b]],opened,own_pair=('a','b')), ())

    def test_same_job_on_conflict_and_on_new_version_after_completed(self):
        t = [100.]
        with MemoryStore(':memory:') as store:
            q = PairReviewQueue(store,clock=lambda:t[0])
            item = Pair('a',1,'b',2)
            self.assertEqual(q.enqueue([item,item]),1)
            first = q.claim()
            self.assertEqual(q.enqueue([Pair('a',2,'b',2)]),0)
            q.settle(first,'version_conflict',fresh_pins=(2,2),retry=True)
            self.assertIsNone(q.claim())
            t[0] += 10
            second = q.claim()
            self.assertEqual(first['id'],second['id'])
            self.assertEqual((second['left_version'],second['right_version']),(2,2))
            q.settle(second,'not_same')
            self.assertEqual(q.enqueue([Pair('a',2,'b',2)]),0)
            self.assertEqual(q.enqueue([Pair('a',3,'b',2)]),1)
            self.assertEqual(q.claim()['id'],first['id'])

    def test_confirmed_merge_retains_pins_and_moves_current_links(self):
        from .processing_merge import merge_confirmed_pair
        from .thought_store import ThoughtStore, ThoughtConflict
        with MemoryStore(':memory:') as store:
            st = ThoughtStore(store)
            add = lambda key,text: st.publish(text, thought_id=key, origin={'scope':'fixture'},
                                             metadata={'verification':'accepted'})
            a,b,c = add('a','Fact A'),add('b','Fact A paraphrased'),add('c','Another fact')
            old=st.connect(b.id,c.id,'an accepted external relation')
            merged=merge_confirmed_pair(st,a,b)
            self.assertEqual(merged.id,a.id)
            self.assertEqual(st.get('b'),merged)
            self.assertEqual(st.get('b',b.version),b)
            self.assertEqual({t.id for t in st.list_thoughts()}, {'a','c'})
            self.assertTrue(any(edge['source_id']=='a' and edge['target_id']=='c' for edge in st.links('a')))
            self.assertIn(old,st.links('b',include_inactive=True))
            with self.assertRaises(ThoughtConflict):
                st.publish('No alias resurrection',thought_id='b',expected_version=merged.version)

    def test_no_merge_across_scopes_and_no_successful_stale_write(self):
        from .processing_merge import merge_confirmed_pair
        from .thought_store import ThoughtStore, ThoughtConflict
        with MemoryStore(':memory:') as store:
            st = ThoughtStore(store)
            a=st.publish('Fact',origin={'scope':'first'},metadata={'verification':'accepted'})
            b=st.publish('Fact',origin={'scope':'different'},metadata={'verification':'accepted'})
            with self.assertRaises(ValueError):
                merge_confirmed_pair(st,a,b)
            st.publish('Changed',thought_id=a.id,expected_version=1)
            with self.assertRaises(ThoughtConflict):
                merge_confirmed_pair(st,a,b)
            self.assertEqual(st.get(b.id),b)

    def test_hosted_maintenance_consumes_pair_and_refuses_one_sided_verdict(self):
        from contextlib import contextmanager
        from .frozen_application_cycle import FrozenApplicationCycle
        from .queue import CaptureQueue
        from .thought_engine import ThoughtEngine
        from .thought_processing import TracedThoughtWorker
        from .thought_store import ThoughtStore
        test=self
        with MemoryStore(':memory:') as store:
            st=ThoughtStore(store)
            a=st.publish('Fact A',origin={'scope':'fiction'},metadata={'verification':'accepted'})
            b=st.publish('A restated',origin={'scope':'fiction'},metadata={'verification':'accepted'})
            decisions=['ambiguous','same']
            turns=[]
            @contextmanager
            def session(role):
                class Peer:
                    def turn(self, request, *, tools, dispatch):
                        turns.append((role,request['operation']))
                        test.assertEqual({x['text'] for x in request['cards']},{'Fact A','A restated'})
                        if role=='author':
                            return {'verdict':'same','duplicate_candidates':[]}
                        test.assertEqual(tools,())
                        return {'verdict':decisions.pop(0)}
                yield Peer()
            def cycle_factory(_):
                return FrozenApplicationCycle(lambda:session('author'),lambda:session('reviewer'))
            queue=PairReviewQueue(store)
            engine=ThoughtEngine(st, model=lambda _:None)
            worker=TracedThoughtWorker(CaptureQueue(store),engine,lane='maintenance',followup_cycle=cycle_factory)
            left,right=sorted((a,b),key=lambda t:t.id)
            self.assertEqual(queue.enqueue([Pair(left.id,1,right.id,1)]),1)
            first=worker.run_once()
            self.assertIsNotNone(first)
            self.assertEqual(len(st.list_thoughts()),2)
            updated=st.publish(a.text,origin=a.origin,metadata={**a.metadata,'test_revision':True},thought_id=a.id,expected_version=1)
            left,right=sorted((updated,b),key=lambda t:t.id)
            self.assertEqual(queue.enqueue([Pair(left.id,left.version,right.id,right.version)]),1)
            self.assertEqual(worker.run_once()['pair_review_job_id'],first['pair_review_job_id'])
            self.assertEqual(len(st.list_thoughts()),1)
            self.assertEqual(st.get(b.id,1),b)
            self.assertEqual(turns,[('author','duplicate_research'),('reviewer','verify_target')]*2)
