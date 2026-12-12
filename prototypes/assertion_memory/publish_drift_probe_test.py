"""Synthetic stock transaction reproduction; no requests to a real provider."""
from contextlib import contextmanager,nullcontext
from unittest.mock import patch
from unittest import TestCase

from .capture_batch import run_next
from .capture_question_research import PreparedProcessing
from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_craft_runner import NativeSession
from .native_checked_main_wire_test import Peer
from .tests.test_capture_batch import CaptureBatchTest as CaptureFixture
from .tests.test_source_window import Cycle,body,draft
from .thought_processing import TracedThoughtWorker

class PublishDriftProbe(TestCase):
    setUp=CaptureFixture.setUp
    capture=CaptureFixture.capture
    status=CaptureFixture.status

    def test_sibling_revision_is_freshly_checked_repeat_of_real_v2(self):
        self.exercise(repeat=True,earlier_changes=True)

    def test_sibling_revision_visible_to_native_new_comparison(self):
        self.exercise(repeat=False,earlier_changes=True)

    def test_real_stock_origin_has_no_scope_but_exact_originating_raw_proves_same_scope(self):
        self.exercise(repeat=True,earlier_changes=True,origin_shape='stock')

    def test_native_receipted_stock_owner_without_scope_can_be_staged(self):
        self.exercise(repeat=True,earlier_changes=True,origin_shape='native')

    def test_identifiable_native_prior_scope_drift_does_not_publish(self):
        self.exercise(repeat=True,earlier_changes=True,origin_shape='native',external='owner_scope')

    def test_fake_retained_origin_is_not_a_staging_permission(self):
        self.exercise(repeat=True,earlier_changes=True,origin_shape='stock',external='made_up_owner')

    def test_original_staged_claim_stale_lease_denies_before_any_write(self):
        self.exercise(repeat=True,earlier_changes=True,origin_shape='stock',external='lease')

    def test_no_sibling_revision_does_not_change_frozen_new_comparison(self):
        self.exercise(repeat=False,earlier_changes=False)

    def test_external_head_change_before_atomic_publish_fails_closed(self):
        self.exercise(repeat=True,earlier_changes=True,external='head')

    def test_external_origin_change_before_atomic_publish_fails_closed(self):
        self.exercise(repeat=False,earlier_changes=True,external='origin')

    def test_two_ordinary_updates_to_same_head_fail_before_checker(self):
        self.exercise(repeat=False,earlier_changes=True,external='overlap')

    def test_staged_material_uses_exact_writer_hash_not_a_loose_text_check(self):
        self.exercise(repeat=False,earlier_changes=True,external='material')

    def test_external_position_change_denies_before_first_write(self):
        self.exercise(repeat=False,earlier_changes=True,external='position')

    def exercise(self, *,repeat,earlier_changes,external=None,origin_shape=None):
        old_text='The kettle holds two liters.'
        new_text='The kettle holds three liters.'
        native_original=origin_shape=='native'
        if native_original:
            from .capture_batch import capture
            from .capture_batch import authorized_machine_batch, capture
            old_message=self.messages[0]|{'message_id':'first-historical-native','scope':'own','position':0,'text':old_text}
            with authorized_machine_batch():
                historical=capture(self.service,'a'*64,[old_message])
            old=self.service.queue.get_event(historical['receipts'][0]['event']['id'])
            start=TracedThoughtWorker.__init__
            def historical_init(w,*args,**kwargs):
                kwargs['_checked_window_slot_factory']=None
                kwargs['_checked_window_eligibility']=None
                return start(w,*args,**kwargs)
            with (patch.object(TracedThoughtWorker,'__init__',historical_init),
                  patch.object(TracedThoughtWorker,'_prepare_source_assertions',return_value=None)):
                self.assertTrue(run_next(self.config,self.store,lambda:False,
                    capture_cycle=lambda _:nullcontext(Cycle(body(draft(old_text,0))))))
            prior,=self.service.thoughts.list_thoughts()
            self.assertEqual(prior.origin,self.service.engine._source_packet(old)[2])
            self.assertNotIn('scope',prior.origin)
        else:
            old=self.service.queue.capture_event(self.session,'preexisting',old_text,
                    source='urn:fiction:prior',scope='own',actor='fiction-user')
            origin=({'kind':'source_interpretation','event_id':old.id,'scope':'own','session_id':self.session}
                    if origin_shape is None else self.service.engine._source_packet(old)[2])
            if origin_shape=='stock':
                self.assertNotIn('scope',origin)
                self.assertEqual(origin['source'],old.source)
            prior=self.service.thoughts.publish(old_text,origin=origin,metadata={'verification':'accepted'},
                bases=[dict(event_id=old.id,span={'start':0,'end':len(old_text)},meaning=old_text)])
        def current_terminal():
            with self.store.transaction() as conn:
                return tuple(conn.execute('SELECT state,error_code FROM memory_capture_batches WHERE batch_id=?',
                                          (self.batch_id,)).fetchone())
        current_text=new_text if repeat and earlier_changes else old_text if repeat else 'The kettle holds its heat for five minutes.'
        inputs=[new_text,current_text]
        messages=list(self.messages)
        if external=='overlap':
            messages.insert(1,messages[0]|{'message_id':'middle','delivery':messages[0]['delivery']|{'seq':2}})
            messages[2]=messages[2]|{'delivery':messages[2]['delivery']|{'seq':3}}
            inputs.insert(1,'The kettle holds four liters.')
        rows=[row|{'position':i+1,'role':'user','actor_id':'fiction-user','scope':'own','text':inputs[i],
                   'delivery':row['delivery']|{'seq':i+1+int(native_original)}}
              for i,row in enumerate(messages)]
        ids=[row['event']['id'] for row in self.capture(rows)['receipts']]
        ledger=[]; initialized=[]; sibling_writes=[]
        def lane(role):
            return nullcontext(NativeSession(Peer(role,ledger),role,
                dict(operations=[],turn_ids={role:[]},tool_results=[]), role,external=True))
        @contextmanager
        def cycles(event_id):
            if not initialized:
                initialized.append(None)
                yield Cycle(body(*(draft(text,i) for i,text in enumerate(inputs))))
            elif event_id in ids[:-1]:
                class OrdinaryCycle:
                    def research(self,research):
                        self_.assertIsNotNone(research.opened.get(prior.id))
                        return ({'target_id':prior.id} if earlier_changes else {}),research.envelope()
                    def verify_target(self,*args,**kwargs):
                        return 'same'
                self_=self
                yield OrdinaryCycle()
            else:
                with FrozenApplicationCycle(lambda:lane('generator'),lambda:lane('reviewer')) as cycle:
                    yield cycle
        original_init=TracedThoughtWorker.__init__
        def init(worker,*args,**kw):
            kw['_checked_window_eligibility']=lambda event,drafts:event.id==ids[-1]
            return original_init(worker,*args,**kw)
        original_commit=PreparedProcessing.commit
        def commit(plan,*a,**k):
            if k.get('_repeat_approval') is not None:
                self.assertEqual(self.service.thoughts.get(prior.id).text,new_text)
                self.assertTrue(self.store._writing)
            result=original_commit(plan,*a,**k)
            if plan.target is not None and plan.target.id==prior.id:
                sibling_writes.append(result)
            return result
        from . import native_assertion_check as binding
        exact_native=binding.native_checked_window_slot
        outside=[]
        def checkpoint(*args,**kwargs):
            slot=exact_native(*args,**kwargs)
            if external=='head':
                outside.append(self.service.thoughts.publish('An external worker measured five liters.',
                    origin=prior.origin,bases=prior.bases,metadata=prior.metadata,
                    thought_id=prior.id,expected_version=prior.version))
            elif external in ('origin','position','owner_scope','lease'):
                with self.store.transaction(write=True) as db:
                    if external=='origin':
                        db.execute("UPDATE memory_raw_events SET actor=? WHERE id=?",('changed-fictional-actor',ids[0]))
                    elif external=='owner_scope':
                        db.execute("UPDATE memory_raw_events SET scope=? WHERE id=?",('foreign-fictional-scope',old.id))
                    elif external=='lease':
                        db.execute("UPDATE memory_capture_jobs SET lease_token=? WHERE event_id=?",('changed-fictional-lease',ids[0]))
                    else:
                        db.execute('UPDATE memory_event_positions SET position=4 WHERE event_id=?',(ids[0],))
            return slot
        fault=nullcontext()
        if external=='material':
            from .prospective_capture import ProspectiveBatch
            exact_prewrite=ProspectiveBatch.prewrite
            def prewrite(obj,db,slots,claims):
                exact_prewrite(obj,db,slots,claims)
                item=obj.by_head[prior.id]
                item.plan.verified[0][0]['text']+=' This was recorded.'
            fault=patch.object(ProspectiveBatch,'prewrite',prewrite)
        forged=nullcontext()
        if external=='made_up_owner':
            from dataclasses import replace
            original_plan=TracedThoughtWorker._prepare_source_assertions
            def make_up_owner(worker,event,drafts):
                values=original_plan(worker,event,drafts)
                return [replace(p,origin=dict(p.origin,event_id=ids[-1])) for p in values]
            forged=patch.object(TracedThoughtWorker,'_prepare_source_assertions',make_up_owner)
        with (patch.object(TracedThoughtWorker,'__init__',init),patch.object(PreparedProcessing,'commit',commit),
              patch.object(binding,'native_checked_window_slot',checkpoint),fault,forged):
            self.assertTrue(run_next(self.config,self.store,lambda:False,capture_cycle=cycles,_native_checked_window=True))
        from .processing_provenance import repeat_sources
        if external in ('overlap','made_up_owner'):
            self.assertFalse(ledger)
            self.assertEqual(current_terminal(),('blocked','batch_ThoughtConflict' if external=='made_up_owner'
                                                else 'batch_source_assertion_plan'))
        else:
            generators=[p for role,p,_ in ledger if role=='generator']
            self.assertTrue(generators,'stock source was rejected before native review')
            reviewers=[p['proposal'] for role,p,_ in ledger if role=='reviewer']
            expected=[(new_text,prior.version+1)] if earlier_changes else [(old_text,prior.version)]
            self.assertEqual([(row['text'],row['version']) for row in generators[0]['comparison']],expected)
            self.assertEqual([p['action'] for p in reviewers],['repeat' if repeat else 'new'])
            if repeat:
                selected=reviewers[0]['candidate']
                self.assertEqual((selected['text'],selected['version']),(new_text,prior.version+1))
            else:
                self.assertEqual([(r['text'],r['version']) for r in reviewers[0]['comparison']],expected)
        if external:
            self.assertEqual(current_terminal()[0],'blocked')
            self.assertFalse(sibling_writes)
            self.assertEqual(self.service.thoughts.get(prior.id),outside[0] if outside else prior)
            self.assertFalse(repeat_sources(self.service.thoughts,prior.id))
        else:
            self.assertEqual(current_terminal(),('completed',None))
            self.assertEqual(len(sibling_writes),int(earlier_changes))
            if earlier_changes:
                self.assertEqual(self.service.thoughts.get(prior.id),sibling_writes[0])
                self.assertEqual(sibling_writes[0].version,prior.version+1)
                self.assertEqual([r['event_id'] for r in repeat_sources(self.service.thoughts,prior.id)],
                                 [ids[-1]] if repeat else [])
            else:
                self.assertEqual(self.service.thoughts.get(prior.id),prior)
        self.assertEqual([self.service.queue.get(e).status for e in ids],
                         ['failed' if external else 'completed']*len(ids))
        with self.store.transaction() as conn:
            self.assertEqual(conn.execute('select count(*) from memory_ingest_receipts').fetchone()[0],len(ids)+int(native_original))
        self.assertEqual(len(self.service.thoughts.list_thoughts()),
            1 if external or repeat else 2 if earlier_changes else 3)


class ProspectiveMaterialPrototype(TestCase):
    """Host-only oracle for the narrow in-batch ordinary single-target update."""
    setUp=CaptureFixture.setUp
    capture=CaptureFixture.capture

    def test_projected_v2_is_seen_by_fresh_repeat_checker_and_matches_atomic_writes(self):
        self.prospective(action='repeat')

    def test_unselected_comparison_is_projected_and_freshly_checked_for_new(self):
        self.prospective(action='new')

    def test_external_head_change_denies_before_any_batch_write(self):
        self.prospective(action='repeat', external=True)

    def test_changed_prospective_material_rolls_whole_atomic_transaction_back(self):
        self.prospective(action='new', material_drift=True)

    def test_external_raw_origin_change_denies_before_any_batch_write(self):
        self.prospective(action='new', raw_external=True)

    def prospective(self, *, action, external=False, material_drift=False, raw_external=False):
        from dataclasses import replace
        from datetime import datetime
        from types import SimpleNamespace
        from .capture_question_research import prepare_assertion
        from .native_assertion_check import (ClosedCatalog,check_native_assertion,
                                               project_assertion_check)
        from .processing_provenance import attach_repeat_source,repeat_sources
        from .thought_engine import ThoughtEngine
        from .thought_publication import _one
        from .thought_selection import ThoughtSelection
        from . import thought_store as stock
        old_text='The kettle holds two liters.'
        new_text='The kettle holds three liters.'
        unrelated='The kettle keeps heat for five minutes.'
        source_text=new_text if action=='repeat' else unrelated
        old=self.service.queue.capture_event(self.session,'prior',old_text,
                    source='urn:fiction:prior',scope='own',actor='fiction-user')
        def basis(raw):
            return dict(event_id=raw.id,span={'start':0,'end':len(raw.prompt)},meaning=raw.prompt)
        canonical=self.service.thoughts
        prior=canonical.publish(old_text,
            origin={'kind':'source_interpretation','event_id':old.id,'scope':'own','session_id':self.session},
            metadata={'verification':'accepted'},bases=[basis(old)])
        rows=[row|{'position':i+1,'role':'user','actor_id':'fiction-user','scope':'own','text':prompt}
              for i,(row,prompt) in enumerate(zip(self.messages,[new_text,source_text]))]
        first,second=[self.service.queue.get_event(row['event']['id']) for row in self.capture(rows)['receipts']]
        owner=self
        class FakeOrdinary:
            def research(self,research):
                owner.assertIsNotNone(research.opened.get(prior.id))
                return {'target_id':prior.id},research.envelope()
            def verify_target(self,*args,**kwargs):
                return 'same'
        planned=prepare_assertion(self.service.engine,first,({'text':new_text,'question':None},[basis(first)]),
                                  lambda:nullcontext(FakeOrdinary()))
        self.assertEqual(planned.target,prior)
        scope=ThoughtSelection(canonical,scope='own',recorded_as_of=first.recorded_at,session_id=self.session,
                               capture_bound=True,agent_bound=True,source_time=True)
        scope.capture_reads_closed=True
        fixed_clock=datetime.fromisoformat('2026-12-11T20:00:00+00:00')
        projected=[]
        class PreviewStore:
            def get(self,*a,**kw):
                return canonical.get(*a,**kw)
            def publish(self,text,question,origin,bases,metadata,thought_id,expected_version):
                self_outer=owner
                self_outer.assertFalse(owner.store._writing)
                self_outer.assertEqual((thought_id,expected_version),(prior.id,prior.version))
                live=canonical.get(thought_id)
                if live!=prior:
                    raise stock.ThoughtConflict('prospective baseline changed')
                with owner.store.transaction() as db:
                    pins=[canonical._pin_basis(db,b) for b in bases]
                mat=stock._publication_material(text=text,question=question,origin=stock._object(origin,'origin'),
                       metadata=stock._object(metadata,'metadata'),pinned=pins)
                result=stock._finalize_publication(live,thought_id=thought_id,material=mat,
                                                  created_at=fixed_clock.isoformat())
                projected.append(result)
                return result.proposed
        scope.thoughts=PreviewStore()
        with self.store.transaction() as db:
            before=self.store._connection.total_changes
            draft_,pins=planned.verified[0]
            seen=_one(SimpleNamespace(thoughts=scope),draft_,pins,planned.origin,planned.target)
            self.assertEqual(before,self.store._connection.total_changes)
        self.assertEqual(len(projected),1)
        effect=projected[0]
        self.assertEqual((seen.id,seen.version,seen.text),(prior.id,prior.version+1,new_text))
        self.assertEqual(effect.proposed,seen)
        self.assertEqual(canonical.get(prior.id),prior)
        no_network_ledger=[]
        class ObservedPeer(Peer):
            def events(self):
                owner.assertFalse(owner.store._connection.in_transaction)
                packet=self.req['proposal']
                owner.assertEqual(packet['comparison'],[dict(option=1,thought_id=seen.id,version=seen.version,text=seen.text)])
                if action=='repeat':
                    owner.assertEqual(packet['candidate']['version'],seen.version)
                else:
                    owner.assertIsNone(packet['candidate'])
                yield from super().events()
        stats=dict(operations=[],turn_ids={'reviewer':[]},tool_results=[])
        reviewer=NativeSession(ObservedPeer('reviewer',no_network_ledger), 'reviewer',stats,'reviewer',external=True)
        def stock_raw_snapshot():
            with self.store.transaction() as db:
                return tuple(db.execute('SELECT id,session_id,prompt,actor,source,scope,metadata FROM memory_raw_events '
                                        'WHERE id IN (?,?) ORDER BY id',(first.id,second.id)).fetchall())
        raw_witness=stock_raw_snapshot()
        catalog=ClosedCatalog([(seen.id,seen.version,seen.text)],
            [(0,second.id,second.prompt,0,len(second.prompt))],exact_read_snapshot=effect.digest)
        proposal=dict(action=action,candidate=1 if action=='repeat' else None,causes=[0])
        self.assertTrue(check_native_assertion(reviewer,catalog,proposal,
            still_current=lambda frozen:frozen is catalog and canonical.get(prior.id)==prior
                and stock_raw_snapshot()==raw_witness,
            verified_draft={'text':source_text,'question':None}))
        self.assertEqual(len(no_network_ledger),1)
        if external:
            outside=canonical.publish('A concurrent update sets a new capacity.',origin=prior.origin,
                bases=prior.bases,metadata=prior.metadata,thought_id=prior.id,expected_version=prior.version)
        if raw_external:
            with self.store.transaction(write=True) as db:
                db.execute("UPDATE memory_raw_events SET actor=? WHERE id=?",('different-fictional-actor',second.id))
        class FixedTimestamp:
            @staticmethod
            def now(_): return fixed_clock
        def write_batch():
            with self.store.transaction(write=True):
                if canonical.get(prior.id)!=effect.old or stock_raw_snapshot()!=raw_witness:
                    raise stock.ThoughtConflict('prewrite witness stale')
                actual_plan=planned
                if material_drift:  # fault injection after independent review
                    draft_,pins=planned.verified[0]
                    actual_plan=replace(planned,verified=((dict(draft_,text=new_text+' The reading was reported.'),pins),))
                with patch.object(stock,'datetime',FixedTimestamp):
                    actual=actual_plan.commit()
                if actual!=effect.proposed:
                    raise stock.ThoughtConflict('actual material diverged from prospective view')
                if action=='repeat':
                    attach_repeat_source(canonical,actual,basis(second))
                else:
                    canonical.publish(source_text,origin=self.service.engine._source_packet(second)[2],
                        bases=[basis(second)],metadata={'verification':'accepted'})
        if external or material_drift or raw_external:
            with self.assertRaisesRegex(stock.ThoughtConflict,'prewrite witness stale' if external or raw_external else 'material diverged'):
                write_batch()
            self.assertEqual(canonical.get(prior.id),outside if external else prior)
            self.assertEqual(len(canonical.list_thoughts()),1)
            self.assertFalse(repeat_sources(canonical,prior.id))
        else:
            write_batch()
            self.assertEqual(canonical.get(prior.id),seen)
            self.assertEqual([r['event_id'] for r in repeat_sources(canonical,prior.id)],
                             [second.id] if action=='repeat' else [])
            self.assertEqual(len(canonical.list_thoughts()),1 if action=='repeat' else 2)
        with self.store.transaction() as conn:
            self.assertEqual(conn.execute('select count(*) from memory_ingest_receipts').fetchone()[0],2)
