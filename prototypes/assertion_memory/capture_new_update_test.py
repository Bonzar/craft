"""A wholly isolated natural two-utterance NEW→UPDATE protocol fixture."""
from contextlib import contextmanager, nullcontext
import json
from unittest import TestCase
from unittest.mock import patch

from .capture_batch import run_next
from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_craft_runner import NativeSession
from .native_checked_main_wire_test import Peer
from .tests import test_capture_batch
from .tests.test_source_window import Cycle,body,draft

class LocalNewThenUpdate(TestCase):
    setUp=test_capture_batch.CaptureBatchTest.setUp
    capture=test_capture_batch.CaptureBatchTest.capture
    status=test_capture_batch.CaptureBatchTest.status

    def case(self, *, related=True, mode=None):
        old='The workshop boiler was measured at eighty degrees.'
        new=('Correction: the same workshop boiler was measured at ninety degrees.' if related
             else 'The workshop boiler has serial number 24.' if mode=='same_object_other_fact'
             else 'The workshop boiler was measured at ninety degrees on January 3, 2026.' if mode=='different_date'
             else 'The storage room boiler was measured at ninety degrees.')
        if mode=='different_date':
            old='The workshop boiler was measured at eighty degrees on January 2, 2026.'
        composed=('The corrected workshop boiler measurement was ninety degrees.' if mode=='revised' else new)
        prefix=('A routine measurement followed. ' if mode=='offset' else '')
        raw_new=prefix+new
        msgs=[m|dict(position=i+1,scope='own',actor_id='fiction-owned-user',role='user',text=text)
              for i,(m,text) in enumerate(zip(self.messages,(old,raw_new)))]
        ids=[r['event']['id'] for r in self.capture(msgs)['receipts']]
        if mode=='tied':
            with self.store.transaction(write=True) as db:
                db.execute('UPDATE memory_event_positions SET position=3 WHERE event_id=?',ids[:1])
        calls=[]; setup=[]
        outer=self
        class SourcePeer(Peer):
            def events(self):
                assert not outer.store._writing and not outer.store._connection.in_transaction
                op=self.req['operation']
                if op=='assertion_choice_proposal':
                    candidates=self.req['comparison']
                    assert len(candidates)==1 and candidates[0]['version']==1 and candidates[0]['text']==old
                    assert outer.service.thoughts.get(candidates[0]['thought_id']) is None
                    earlier=candidates[0]['source_comparison']
                    assert (earlier['event_id'],earlier['span'],earlier['text'],earlier['origin']['actor'])==(
                        ids[0],[0,len(old)],old,'fiction-owned-user')
                    result=dict(action='update' if related else 'new',
                                candidate=999 if mode=='unissued' else candidates[0]['option'] if related else None,
                                causes=[f['option'] for f in self.req['verified_sources']])
                elif op=='revise_assertion':
                    assert self.req['previous']['version']==1 and self.req['previous']['text']==old
                    assert self.req['previous']['source_comparison']['text']==old
                    assert self.req['verified_update']['text']==new and [t.strip() for t in self.req['new_evidence']]==[new]
                    result=dict(text=composed,retain_previous_time=False)
                elif op=='review_assertion_revision':
                    assert self.req['previous']['text']==old and self.req['candidate']['text']==composed
                    result=dict(accepted=True,feedback='')
                else:
                    p=self.req['proposal']
                    if mode=='invalid_hint' and p['draft']['text']==new:
                        assert p['technical_advisory']=='source_comparison_unavailable'
                        assert p['action']=='new' and not p['comparison']
                    if p['action']=='update':
                        assert p['draft']['text']==(new if mode=='unissued' else composed)
                        comparison,=p['comparison']
                        assert comparison['version']==1 and comparison['source_comparison']['text']==old
                        assert comparison['source_comparison']['event_id']==ids[0]
                        assert [(x['event_id'],x['span'],x['text'].strip()) for x in p['causes']]==[
                            (ids[1],[len(prefix),len(raw_new)],new)]
                    if mode=='unissued' and p['action']=='update':
                        assert p['mechanical']=={'ready_to_write':False,'category':'assertion_candidate_unavailable'}
                    else:
                        assert p['mechanical']['ready_to_write']
                    if 'candidate' in p and p['candidate'] is not None:
                        assert p['candidate']['version']==1 and p['candidate']['text']==old
                        assert outer.service.thoughts.get(p['candidate']['thought_id']) is None
                    result={'verdict':dict(decision='yes')}
                yield 'turn/completed',{'threadId':self.params['threadId'],'turn':{'id':self.id,'status':'completed',
                    'items':[{'id':'final','type':'agentMessage','phase':'final_answer','text':json.dumps(result)}]}}
        def lane(role):
            return nullcontext(NativeSession(SourcePeer(role,calls),role,
                                    dict(operations=[],turn_ids={role:[]},tool_results=[]),role,external=True))
        @contextmanager
        def cycle(event_id):
            if not setup:
                setup.append(event_id)
                class Setup(Cycle):
                    def construct(self,envelope):
                        data=json.loads(envelope.payload)
                        fragments=[f for contents in data['slots'].values()
                                   for r in contents if r['role']=='source' for f in r['fragments']]
                        a,=[f['option'] for f in fragments if f['text'].strip()==old]
                        b,=[f['option'] for f in fragments if f['text'].strip()==new]
                        draft_body=body(draft(old,a),draft(new,b))
                        if mode!='no_hint':
                            draft_body['comparison_refs']=[dict(target_fragment=b,earlier_fragment=(999 if mode=='invalid_hint' else a))]
                        return draft_body
                yield Setup(body())
            else:
                with FrozenApplicationCycle(lambda:lane('generator'),lambda:lane('reviewer')) as c:
                    yield c
        from .thought_processing import TracedThoughtWorker
        bound_source=TracedThoughtWorker._source
        def source(worker,claim):
            if mode=='rollback' and claim.job.event_id==ids[1]:
                assert self.store._writing
                assert len(self.service.thoughts.list_thoughts())==1
                from .model import ModelError
                raise ModelError('synthetic second-slot rollback control')
            return bound_source(worker,claim)
        with patch.object(TracedThoughtWorker,'_source',source):
            self.assertTrue(run_next(self.config,self.store,lambda:False,capture_cycle=cycle,_native_checked_window=True))
        if mode in ('rollback','unissued','tied'):
            self.assertEqual(self.status()[0],'blocked')
            self.assertEqual([self.service.queue.get(i).status for i in ids],['failed']*2)
            self.assertFalse(self.service.thoughts.list_thoughts())
            with self.store.transaction() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM memory_ingest_receipts').fetchone()[0],2)
                self.assertEqual(db.execute('SELECT count(*) FROM memory_thought_versions').fetchone()[0],0)
            if mode=='unissued':
                self.assertTrue(any(p.get('proposal',{}).get('mechanical',{}).get('category')=='assertion_candidate_unavailable'
                                    for _,p,_ in calls))
            return
        self.assertEqual(tuple(self.status()),('completed',None))
        self.assertEqual([self.service.queue.get(i).status for i in ids],['completed']*2)
        self.assertEqual(self.capture(msgs)['receipts'][-1]['event']['id'],ids[1])
        with self.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM memory_ingest_receipts').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM memory_thought_aliases').fetchone()[0],0)
        expected_update=related and mode not in ('no_hint','invalid_hint')
        self.assertEqual([packet['proposal']['action'] for _,packet,_ in calls if packet['operation']=='assertion_choice_verdict'],
                         ['new','update' if expected_update else 'new'])
        if mode in ('no_hint','invalid_hint'):
            self.assertFalse(any(request['operation']=='assertion_choice_proposal' for _,request,_ in calls))
        heads=self.service.thoughts.list_thoughts()
        if expected_update:
            self.assertEqual(len(heads),1)
            current=heads[0];self.assertEqual((current.version,current.text),(2,composed))
            original=self.service.thoughts.get(current.id,1)
            self.assertEqual(original.text,old)
            self.assertEqual(current.origin,original.origin)
            self.assertEqual([(b['event_id'],b['meaning']) for b in original.bases],[(ids[0],old)])
            self.assertEqual([(b['event_id'],b['span'],b['meaning'].strip()) for b in current.bases if 'event_id' in b],
                             [(ids[1],{'start':len(prefix),'end':len(raw_new)},new)])
            self.assertEqual([(b['thought_id'],b['version']) for b in current.bases if 'thought_id' in b],[(current.id,1)])
        else:
            self.assertEqual({(h.version,h.text) for h in heads},{(1,old),(1,new)})

    def test_second_original_source_updates_the_not_yet_written_new_thought(self):
        self.case()
    def test_same_batch_related_words_do_not_force_merging_other_object(self):
        self.case(related=False)
    def test_current_quote_at_different_later_raw_offset_rebounds_exactly(self):self.case(mode='offset')
    def test_intermediate_create_rolls_back_if_later_slot_fails(self):self.case(mode='rollback')
    def test_unissued_update_option_shows_full_draft_and_warning_but_false_yes_never_writes(self):self.case(mode='unissued')
    def test_later_stored_position_does_not_grant_prospective_update_authority(self):self.case(mode='tied')
    def test_unrelated_without_hint_remains_ordinary_new(self):self.case(related=False,mode='no_hint')
    def test_same_object_different_fact_with_hint_still_new(self):self.case(related=False,mode='same_object_other_fact')
    def test_same_object_different_calendar_dates_as_distinct_reported_text(self):self.case(related=False,mode='different_date')
    def test_no_hint_recall_limit_is_visible_without_forced_comparison(self):self.case(mode='no_hint')
    def test_unissued_hint_advisory_cannot_act_as_update_permission(self):self.case(mode='invalid_hint')
    def test_main_can_recompose_full_final_update_after_exact_staged_v1(self):
        self.case(mode='revised')
