"""Provider-free controls for evidence roles in ordinary assertion revision."""
from contextlib import contextmanager, nullcontext
import json
from unittest import TestCase

from .capture_question_research import prepare_assertion
from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_craft_runner import NativeSession
from .native_checked_main_wire_test import Peer
from .model import ModelError
from .queue import CaptureQueue
from .storage import MemoryStore
from .thought_service import ThoughtService


class OrdinaryRevisionProvenanceControls(TestCase):
    REFERENT='In this dialogue, it means the workshop kettle. '
    STALE='Two liters.'
    CORRECTION='Correction: it holds three liters.'
    PREVIOUS_TEXT='The workshop kettle holds two liters.'
    CURRENT_TEXT='The workshop kettle holds three liters.'

    def fixture(self, *, prior_span=None, from_extraction=False, repair_selection=False,
                stale_policy='discard', role='referent'):
        db=self.enterContext(MemoryStore(':memory:'))
        service=ThoughtService(db)
        queue=CaptureQueue(db)
        first=queue.capture_event('fixture-session','old',self.REFERENT+self.STALE,
                            source='fixture://old',scope='public',actor='fixture-user',position=1)
        def span(event,start,end):
            return {'event_id':event.id,'span':{'start':start,'end':end},'meaning':event.prompt[start:end]}
        old=service.thoughts.publish(self.PREVIOUS_TEXT,
                 origin=service.engine._source_packet(first)[2],bases=[span(first,0,len(first.prompt))],
                 metadata={'verification':'accepted'})
        current=queue.capture_event('fixture-session','current',self.CORRECTION,
                          source='fixture://current',scope='public',actor='fixture-user',position=2)
        current_pin=span(current,0,len(current.prompt))
        selected=None
        if prior_span=='identity':
            selected=span(first,0,len(self.REFERENT))
        elif prior_span=='old_value':
            selected=span(first,len(self.REFERENT),len(first.prompt))
        retained=(span(first,0,len(self.REFERENT)) if repair_selection else
                  None if prior_span=='old_value' and stale_policy=='discard' else selected)
        offered_earlier=(span(first,0,len(self.REFERENT)) if repair_selection else selected)
        draft={'text':self.CURRENT_TEXT,'question':None}
        verified=[current_pin]+([selected] if selected and from_extraction else [])
        traces=[]
        extracted_options={}
        test=self
        class OrdinaryPeer(Peer):
            def events(self):
                req=self.req
                op=req['operation']
                if op=='research':
                    test.assertIn(old.id,{row['thought_id'] for row in req['supporting_thought_candidates']})
                    by_text={f['text']:f['option'] for row in req['dialogue_context']
                             for f in row['fragments']}
                    current_option,=[f['option'] for row in req['dialogue_context']
                                     if row.get('dialogue_context')=='verified_assertion_basis'
                                     for f in row['fragments'] if f['text']==test.CORRECTION]
                    extracted_options.update(current=current_option,identity=by_text[test.REFERENT])
                    refs=[current_option]
                    if selected:
                        refs.append(by_text[selected['meaning']])
                    result={'target_id':old.id,'needs_detail':None,'reuse_id':None,'resolved_question':None,
                            'thoughts':[] if from_extraction else [draft|{'support_fragments':refs}]}
                elif op=='verify':
                    slots=req['snapshot']['slots']
                    texts={f['option']:f['text'] for rows in slots.values() for row in rows for f in row.get('fragments',[])}
                    (slot,offered),=req['offered']
                    earlier=offered_earlier if any(q['operation']=='repair' for _,q,_ in traces) else selected
                    test.assertEqual([texts[i] for i in offered['support_fragments']],
                            [test.CORRECTION]+([earlier['meaning']] if earlier else []))
                    if repair_selection and earlier==selected:
                        result={'accepted':[],'objections':[{'slot':slot,
                                'option':offered['support_fragments'][-1], 'reason':'scope_mismatch',
                                'repair_hint':'The superseded amount does not identify the kettle or ground the new value.'}]}
                    else:
                        result={'accepted':[slot],'objections':[]}
                elif op=='repair':
                    objection,=req['objections']
                    test.assertEqual(objection['frozen_excerpt'],test.STALE)
                    result={str(objection['slot']):draft|{'support_fragments':[
                        extracted_options['current'],extracted_options['identity']]}}
                elif op=='verify_target':
                    test.assertEqual((req['target']['id'],req['target']['version']),(old.id,1))
                    result={'verdict':'same'}
                elif op=='revise_assertion':
                    closed=req.get('ordinary_revision_sources')
                    result={'text':test.CURRENT_TEXT if req['feedback'] or (prior_span=='old_value' and not repair_selection)
                                           else test.PREVIOUS_TEXT,'retain_previous_time':False}
                    if closed:
                        assert 'retained_earlier' in self.ledger[-1][2]['required']
                        e,=closed['earlier']
                        assert e['text']==offered_earlier['meaning']
                        choices=[] if (prior_span=='old_value' and not repair_selection
                            and req['feedback'] and stale_policy=='discard') else [dict(
                                option=e['option'] if stale_policy!='forged' else 991,role=role)]
                        result['retained_earlier']=choices
                elif op=='review_assertion_revision':
                    packet=req.get('ordinary_revision_sources')
                    assert set(req['candidate'])==({'text','retain_previous_time','retained_earlier'} if packet else
                                                    {'text','retain_previous_time'})
                    wrong=False
                    if packet:
                        assert packet['predecessor']==dict(thought_id=old.id,version=1,role='history')
                        quote,=packet['current']
                        assert (quote['event_id'],quote['text'],quote['span'])==(
                            current.id,test.CORRECTION,current_pin['span'])
                        choices=req['candidate']['retained_earlier']
                        by_opt={row['option']:row for row in packet['earlier']}
                        ready=req['code_validation']['ready_to_write']
                        if stale_policy=='forged':
                            assert not ready and req['code_validation']['earlier_grounding']=='invalid_earlier_selection'
                            assert self.ledger[-1][2]['properties']['accepted']['enum']==[False]
                            result={'accepted':True,'feedback':'Fixture false YES cannot approve invalid grounds.'}
                            yield 'turn/completed',{'threadId':self.params['threadId'],'turn':{'id':self.id,
                                'status':'completed','items':[{'id':'final','type':'agentMessage',
                                    'phase':'final_answer','text':json.dumps(result)}]}}
                            return
                        assert ready
                        wrong=any(by_opt[row['option']]['text']==test.STALE for row in choices)
                    result={'accepted':not wrong and req['candidate']['text']==test.CURRENT_TEXT,
                            'feedback':('Remove the superseded excerpt from the retained earlier roles.'
                                        if wrong else 'Do not preserve a superseded capacity.')}
                else:
                    raise AssertionError(op)
                yield 'turn/completed',{'threadId':self.params['threadId'],'turn':{'id':self.id,'status':'completed',
                   'items':[{'id':'final','type':'agentMessage','phase':'final_answer','text':json.dumps(result)}]}}
        def lane(role):
            return nullcontext(NativeSession(OrdinaryPeer(role,traces),role,
                  dict(operations=[],turn_ids={role:[]},tool_results=[]),role,external=True))
        @contextmanager
        def cycle():
            with FrozenApplicationCycle(lambda:lane('generator'),lambda:lane('reviewer')) as c:
                yield c
        if stale_policy in ('refuse','forged'):
            marker='did not retain verified unchanged facts'
            with self.assertRaisesRegex(ModelError,marker):
                prepare_assertion(service.engine,current,(draft,verified),cycle)
            self.assertEqual(service.thoughts.get(old.id),old)
            self.assertIsNone(service.thoughts.get(old.id,2))
            observed=[r for _,r,_ in traces if r['operation']=='review_assertion_revision']
            self.assertEqual(len(observed),2)
            return
        plan=prepare_assertion(service.engine,current,(draft,verified),cycle)
        self.assertEqual(service.thoughts.get(old.id),old)
        stored=plan.commit()
        self.assertEqual((stored.id,stored.version,stored.text,stored.origin),
                         (old.id,2,self.CURRENT_TEXT,old.origin))
        self.assertEqual([(p['thought_id'],p['version']) for p in stored.bases if 'thought_id' in p],[(old.id,1)])
        raw=[p for p in stored.bases if 'event_id' in p]
        allowed=[current_pin]+([retained] if retained else [])
        def signature(pin):return pin['event_id'],pin['span'],pin['meaning']
        self.assertEqual([signature(p) for p in raw],[signature(p) for p in allowed])
        revisions=[r for _,r,_ in traces if r['operation']=='review_assertion_revision']
        self.assertEqual([r['candidate']['text'] for r in revisions],
                         [self.CURRENT_TEXT if prior_span=='old_value' and not repair_selection else self.PREVIOUS_TEXT,self.CURRENT_TEXT])
        self.assertEqual([r['new_evidence'] for r in revisions],[[self.CORRECTION]]*2)
        for req in revisions:
            self.assertNotIn('support_fragments',req['verified_update'])
            self.assertNotIn('snapshot',req)
        return [p['meaning'] for p in raw],revisions

    def test_checker_sees_exact_referent_and_keeps_it_without_stripping(self):
        raw,reviews=self.fixture(prior_span='identity')
        self.assertEqual(raw,[self.CORRECTION,self.REFERENT])
        self.assertEqual(reviews[-1]['candidate']['retained_earlier'][0]['role'],'referent')

    def test_checker_rejects_old_value_even_when_revised_text_is_already_correct(self):
        self.CORRECTION='Correction: the workshop kettle holds three liters.'
        raw,reviews=self.fixture(prior_span='old_value')
        self.assertEqual(raw,[self.CORRECTION])
        self.assertEqual(reviews[0]['ordinary_revision_sources']['earlier'][0]['text'],self.STALE)
        self.assertTrue(reviews[0]['candidate']['retained_earlier'])
        self.assertEqual(reviews[1]['candidate']['retained_earlier'],[])

    def test_old_value_does_not_publish_when_main_refuses_to_repair_evidence(self):
        self.fixture(prior_span='old_value',stale_policy='refuse')

    def test_main_cannot_select_unissued_earlier_raw(self):
        self.fixture(prior_span='identity',stale_policy='forged')

    def test_supplemental_extraction_pin_also_reaches_independent_revision_review(self):
        raw,reviews=self.fixture(prior_span='identity',from_extraction=True)
        self.assertEqual(raw,[self.CORRECTION,self.REFERENT])
        self.assertEqual(reviews[-1]['ordinary_revision_sources']['earlier'][0]['text'],self.REFERENT)

    def test_existing_early_review_can_require_main_to_reselect_exact_support(self):
        raw,_=self.fixture(prior_span='old_value',repair_selection=True)
        self.assertEqual(raw,[self.CORRECTION,self.REFERENT])

    def test_joint_supported_unchanged_detail_may_keep_earlier_exact_ground(self):
        self.REFERENT='The workshop kettle is kept in the blue cabinet. '
        self.CORRECTION='Correction: the workshop kettle holds three liters.'
        self.PREVIOUS_TEXT='The workshop kettle is kept in the blue cabinet and holds two liters.'
        self.CURRENT_TEXT='The workshop kettle is kept in the blue cabinet and holds three liters.'
        raw,reviews=self.fixture(prior_span='identity',role='still_supported_detail')
        self.assertEqual(raw,[self.CORRECTION,self.REFERENT])
        self.assertEqual(reviews[-1]['candidate']['retained_earlier'][0]['role'],'still_supported_detail')
