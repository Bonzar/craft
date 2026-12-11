"""Characterize the stock CREATE boundary before enabling a binary receipt."""
from unittest import TestCase
from .capture_question_research import PreparedProcessing
from . import native_assertion_check_wire_test as wire_fixture
from .storage import MemoryStore
from .thought_worker import ThoughtWorker


class CreateStockBoundary(TestCase):
    def test_create_has_no_attempt_identity_before_stock_worker_completes_lease(self):
        with MemoryStore(':memory:') as db:
            svc,prior,research=wire_fixture.AssertionOptionalWireTest.prepared(self,db)
            basis,=research.assertion[2]
            worker=ThoughtWorker(svc.queue,svc.engine,processing_session_ids=('scope-thread',))
            claim=worker._claim_source(event_id=basis['event_id'])
            self.assertIsNotNone(claim)
            plan=PreparedProcessing(research,
                {'event_id':basis['event_id'],'scope':'own','kind':'source_interpretation'},
                verified=(({'text':'The crate arrived.','question':None},[basis]),))
            with db.transaction(write=True) as sql:
                svc.queue._assert_owned(sql,claim)
                first=plan.commit()
                svc.queue._assert_owned(sql,claim)
                second=plan.commit()
                self.assertNotEqual(first.id,second.id)
                self.assertEqual(first.bases,second.bases)
                self.assertEqual(first.origin,second.origin)
                self.assertNotEqual(first.id,prior.id)
                self.assertEqual(sql.execute("SELECT status FROM memory_capture_jobs WHERE id=?",(claim.job.id,)).fetchone()[0],
                    'running')

    def test_stock_capture_selection_denies_deterministic_new_id_and_rolls_back(self):
        with MemoryStore(':memory:') as db:
            svc,prior,research=wire_fixture.AssertionOptionalWireTest.prepared(self,db)
            basis,=research.assertion[2]
            origin={'event_id':basis['event_id'],'scope':'own','kind':'source_interpretation'}
            with self.assertRaisesRegex(PermissionError,'outside the capture snapshot'):
                with db.transaction(write=True):
                    svc.thoughts.publish('uncommitted sibling',origin=prior.origin,bases=prior.bases,
                                         metadata=prior.metadata)
                    research.selection.publish('The crate arrived.',origin=origin,bases=[basis],
                                               thought_id='thought-'+'a'*32,expected_version=0)
            self.assertEqual([t.id for t in svc.thoughts.list_thoughts()],[prior.id])

    def claimed_slot(self,db):
        from types import SimpleNamespace
        from unittest.mock import patch
        from .frozen_application_cycle import FrozenApplicationCycle
        from .frozen_craft_runner import NativeSession
        from .native_assertion_check import review_claimed_create
        svc,prior,research=wire_fixture.AssertionOptionalWireTest.prepared(self,db,new_fixture=True)
        basis,=research.assertion[2]
        worker=ThoughtWorker(svc.queue,svc.engine,processing_session_ids=('scope-thread',))
        claim=worker._claim_source(event_id=basis['event_id'])
        self.assertIsNotNone(claim)
        event=svc.queue.get_event(basis['event_id'])
        envelope=research.envelope()
        peer=wire_fixture.Peer()
        stats=dict(operations=[],turn_ids={'reviewer-fixture':[]},tool_results=[])
        reviewer=NativeSession(peer,'reviewer-fixture',stats,'reviewer',external=True)
        cycle=FrozenApplicationCycle(None,None)
        cycle._envelope=envelope
        with patch.object(cycle,'_review_session',return_value=reviewer):
            receipt=review_claimed_create(cycle,envelope,research,dict(action='new',candidate=None,causes=[0]),
                                          svc.queue,claim)
        self.assertIsNotNone(receipt)
        self.assertEqual(peer.packet['proposal']['draft']['text'],'Seal number is 51.')
        self.assertEqual(peer.packet['proposal']['comparison'][0]['version'],prior.version)
        replay=SimpleNamespace(confirm=lambda:None,clear=lambda *_:None)
        return svc,prior,worker,claim,event,receipt,replay

    def test_one_sealed_create_uses_stock_completion_once_even_same_outer_transaction(self):
        from .queue import LeaseLost
        with MemoryStore(':memory:') as db:
            svc,prior,worker,claim,event,receipt,replay=self.claimed_slot(db)
            with db.transaction(write=True):
                worker._process_source_claim(claim,event,[],replay,resumed=False,_checked_create=receipt)
                with self.assertRaises(LeaseLost):
                    worker._process_source_claim(claim,event,[],replay,resumed=False,_checked_create=receipt)
            job=svc.queue.get(claim.job.id)
            self.assertEqual((job.status,job.phase),('completed','done'))
            [created]=job.extracted_ids
            self.assertEqual(svc.thoughts.get(created).text,'Seal number is 51.')
            self.assertEqual({t.id for t in svc.thoughts.list_thoughts()},{prior.id,created})
            with self.assertRaises(LeaseLost):
                worker._process_source_claim(claim,event,[],replay,resumed=False,_checked_create=receipt)

    def test_abort_rolls_back_thought_and_native_completion_then_same_lease_can_commit(self):
        from types import SimpleNamespace
        with MemoryStore(':memory:') as db:
            svc,prior,worker,claim,event,receipt,replay=self.claimed_slot(db)
            def abort():
                raise RuntimeError('synthetic completion abort')
            with self.assertRaisesRegex(RuntimeError,'synthetic completion abort'):
                worker._process_source_claim(claim,event,[],
                    SimpleNamespace(confirm=abort,clear=lambda *_:None),resumed=False,_checked_create=receipt)
            self.assertEqual([x.id for x in svc.thoughts.list_thoughts()],[prior.id])
            self.assertEqual(svc.queue.get(claim.job.id).status,'running')
            self.assertEqual(svc.queue.get(claim.job.id).extracted_ids,[])
            worker._process_source_claim(claim,event,[],replay,resumed=False,_checked_create=receipt)
            self.assertEqual(len(svc.queue.get(claim.job.id).extracted_ids),1)

    def test_stock_verified_empty_control_remains_success_not_missing_approval(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        with MemoryStore(':memory:') as db:
            svc,prior,worker,claim,event,_receipt,replay=self.claimed_slot(db)
            with patch.object(worker,'_source_extractor',return_value=nullcontext(SimpleNamespace(extract=lambda *_:[]))):
                worker._process_source_claim(claim,event,[],replay,resumed=False)
            job=svc.queue.get(claim.job.id)
            self.assertEqual((job.status,job.phase,job.extracted_ids),('completed','done',[]))
            self.assertEqual([x.id for x in svc.thoughts.list_thoughts()],[prior.id])

    def test_wrong_scope_lease_stale_head_and_changed_raw_publish_nothing(self):
        from dataclasses import replace
        from unittest.mock import patch
        from .model import ModelError
        from .queue import LeaseLost
        from .thought_store import ThoughtConflict
        for mode in ('scope','lease','prior','raw'):
            with self.subTest(mode=mode),MemoryStore(':memory:') as db:
                svc,prior,worker,claim,event,receipt,replay=self.claimed_slot(db)
                if mode=='scope':
                    with self.assertRaisesRegex(ModelError,'does not bind'):
                        worker._process_source_claim(claim,replace(event,scope='outside'),[],
                                                          replay,resumed=False,_checked_create=receipt)
                elif mode=='lease':
                    with patch.object(svc.queue,'_time',return_value='9999-12-31T00:00:00+00:00'):
                        with self.assertRaises(LeaseLost):
                            worker._process_source_claim(claim,event,[],replay,resumed=False,_checked_create=receipt)
                else:
                    if mode=='prior':
                        svc.thoughts.publish('Amended prior.',origin=prior.origin,bases=prior.bases,
                            metadata=prior.metadata,thought_id=prior.id,expected_version=prior.version)
                    else:
                        with db.transaction(write=True) as sql:
                            sql.execute('UPDATE memory_raw_events SET prompt=? WHERE id=?',
                                        ('changed source bytes',event.id))
                    with self.assertRaisesRegex(ThoughtConflict,'evidence changed'):
                        worker._process_source_claim(claim,event,[],replay,resumed=False,_checked_create=receipt)
                self.assertEqual([t.id for t in svc.thoughts.list_thoughts()],[prior.id])
                self.assertEqual(svc.queue.get(claim.job.id).extracted_ids,[])
