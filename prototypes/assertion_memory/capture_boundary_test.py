"""Regression for the same three source messages across a natural batch boundary."""
from unittest import TestCase
from contextlib import contextmanager, nullcontext, ExitStack
import json
from prototypes.assertion_memory.capture_batch import run_next
from prototypes.assertion_memory import capture_new_update_test
from prototypes.assertion_memory.frozen_application_cycle import FrozenApplicationCycle
from prototypes.assertion_memory.frozen_craft_runner import NativeSession
from prototypes.assertion_memory.native_checked_main_wire_test import Peer
from prototypes.assertion_memory.tests.test_source_window import Cycle,body,draft
RAW=('The workshop kettle holds two liters.',
     'Correction: the same workshop kettle holds three liters, not two.',
     'The workshop kettle is made of stainless steel.')
def compare(cuts):
    t=capture_new_update_test.LocalNewThenUpdate()
    with ExitStack() as stack:
        stack.callback(t.doCleanups)
        t.setUp()
        rows=[t.messages[0]|dict(message_id='synthetic-'+str(i),position=i,scope='own',actor_id='fiction-user',role='user',
            text=raw,delivery=t.messages[0]['delivery']|{'seq':i}) for i,raw in enumerate(RAW,1)]
        calls=[]; staged_hidden=[]; source_ids={}
        class DecisionPeer(Peer):
            def events(self):
                q=self.req
                assert not t.store._connection.in_transaction
                op=q['operation']
                if op=='assertion_choice_proposal':
                    selected=[h for h in q['comparison'] if h['text']==RAW[0]]
                    offered='update' in self.ledger[-1][2]['properties']['action']['enum']
                    if q['draft']['text']==RAW[1] and selected and offered:
                        staged_hidden.append(t.service.thoughts.get(selected[0]['thought_id']) is None)
                        action,choice='update',selected[0]['option']
                    else:
                        action,choice='new',None
                    result=dict(action=action,candidate=choice,causes=[f['option'] for f in q['verified_sources']])
                elif op=='revise_assertion': result=dict(text=RAW[1],retain_previous_time=False)
                elif op=='review_assertion_revision': result=dict(accepted=True,feedback='')
                elif op=='assertion_choice_verdict':
                    assert q['proposal']['mechanical']['ready_to_write']
                    result={'verdict':dict(decision='yes')}
                else: raise AssertionError(op)
                yield 'turn/completed',{'threadId':self.params['threadId'],'turn':{'id':self.id,'status':'completed',
                    'items':[{'id':'final','type':'agentMessage','phase':'final_answer','text':json.dumps(result)}]}}
        def lane(role):
            return nullcontext(NativeSession(DecisionPeer(role,calls),role,
                dict(operations=[],turn_ids={role:[]},tool_results=[]),role,external=True))
        for lo,hi in zip((0,*cuts),(*cuts,3)):
            t.batch_id=hex(hi)[2:]*64
            ids=[r['event']['id'] for r in t.capture(rows[lo:hi])['receipts']]
            source_ids.update(zip(ids,range(lo+1,hi+1)))
            opened=[]
            class Extract(Cycle):
                def construct(self,envelope):
                    slots=json.loads(envelope.payload)['slots']
                    fps={f['text'].strip():f['option'] for rs in slots.values() for row in rs if row['role']=='source'
                         for f in row['fragments'] if f['text'].strip() in RAW}
                    res=body(*(draft(raw,fps[raw]) for raw in RAW[lo:hi]))
                    if lo==0 and hi>1:
                        res['comparison_refs']=[dict(target_fragment=fps[RAW[1]],earlier_fragment=fps[RAW[0]])]
                    return res
            @contextmanager
            def cycle(event_id):
                if not opened:
                    opened.append(event_id)
                    yield Extract(body())
                else:
                    with FrozenApplicationCycle(lambda:lane('generator'),lambda:lane('reviewer')) as c:
                        yield c
            assert run_next(t.config,t.store,lambda:False,capture_cycle=cycle,_native_checked_window=True)
            assert all(t.service.queue.get(e).status=='completed' for e in ids)
        outcome=[]
        for h in t.service.thoughts.list_thoughts():
            history=[]
            for v in range(1,h.version+1):
                hv=t.service.thoughts.get(h.id,v)
                history.append((hv.text,[source_ids[p['event_id']] for p in hv.bases if 'event_id' in p],hv.origin.get('actor')))
            outcome.append(history)
        return sorted(outcome),staged_hidden
class BatchBoundaryTest(TestCase):
    def test_same_fact_history_attribution_and_independent_fact_across_boundary(self):
        together, hidden = compare(())
        split, visible = compare((1,))
        self.assertEqual(hidden, [True])
        self.assertEqual(visible, [False])
        self.assertEqual(together, split)
        self.assertEqual(together, [
            [(RAW[0], [1], 'fiction-user'), (RAW[1], [2], 'fiction-user')],
            [(RAW[2], [3], 'fiction-user')],
        ])
