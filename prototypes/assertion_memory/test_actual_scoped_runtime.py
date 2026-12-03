"""Deterministic isolated proof with real MemoryStore, ThoughtStore and ThoughtEngine.

Run against eafd650 with scoped reservation patch and test candidate modules.
No provider/network calls. Use only the fictional SQLite fixtures below.
"""
from contextlib import nullcontext
from dataclasses import dataclass
from types import SimpleNamespace as NS
from unittest.mock import patch
import unittest

from .atomic_batch_reservations import Reservation, publication_slot
from .queue import CaptureQueue
from .processing_duplicates import Pair
from .scoped_batch_coordinator import prepare_batch, publish_batch
from .scoped_batch_seed import UnsafeProjection
from .scoped_runtime_factory import IsolatedScopedFactory
from .storage import MemoryStore
from .thought_engine import ThoughtEngine
from .thought_selection import ThoughtSelection
from .thought_store import ThoughtStore

DATE="2026-12-03T10:00:00.000000+00:00"
A="2026-12-03T10:01:00.000000+00:00"
B="2026-12-03T10:02:00.000000+00:00"
SESSION="autocapture-fictional-runtime"
SCOPE="scope"


@dataclass
class DeterministicPlan:
    engine: object
    event: object
    current: object
    draft: str

    def commit(self):
        archive=self.engine.thoughts
        # Use real ThoughtStore.publish, pinning hashes and versions as usual.
        if archive.get(self.current.id) != self.current:
            raise UnsafeProjection("stale reviewed head")
        basis={"event_id":self.event.id}
        origin={"event_id":self.event.id,"kind":"source_interpretation",
                "scope":SCOPE,"session_id":SESSION,"recorded_at":self.event.recorded_at}
        if self.draft=="refine":
            return archive.publish("coarse once",origin=origin,
                bases=[basis,{"thought_id":self.current.id,"version":self.current.version}],
                thought_id=self.current.id,expected_version=self.current.version)
        return archive.publish("dependent uses "+self.current.text,
            origin=origin,bases=[basis,{"thought_id":self.current.id,"version":self.current.version}])


class RealScopedRuntime(unittest.TestCase):
    def setUp(self):
        self.store=MemoryStore(":memory:")
        self.addCleanup(self.store.close)
        self.queue=CaptureQueue(self.store)
        self.archive=ThoughtStore(self.store)
        self.engine=ThoughtEngine(self.archive,None)
        self.events=tuple(NS(id=ident,recorded_at=time,session_id=SESSION,scope=SCOPE)
                          for ident,time in (("a",A),("b",B)))
        with self.store.transaction(write=True) as db:
            for n,ident,session,scope,stamp in ((1,"before",SESSION,SCOPE,DATE),
                    (3,"a",SESSION,SCOPE,A),(5,"outside","different","outside",DATE),
                    (8,"b",SESSION,SCOPE,B)):
                db.execute("INSERT INTO memory_raw_events(rowid,id,session_id,turn_id,prompt,actor,source,"
                           "scope,recorded_at,metadata) VALUES(?,?,?,'turn',?,'user','fixture',?,?,'{}')",
                           (n,ident,session,ident,scope,stamp))
                db.execute("INSERT INTO memory_event_positions VALUES(?,?)",(ident,n))
                db.execute("INSERT INTO memory_capture_jobs(id,event_id,status,phase,updated_at,available_at)"
                           " VALUES(?,?,'completed','done',?,?)",(ident,ident,stamp,stamp))
            db.execute("CREATE TABLE eval_receipt(batch_id, source_id PRIMARY KEY,ordinal)")
        self.old=self.archive.publish("coarse repeatedly",thought_id="coarse",expected_version=0,
             origin={"kind":"source_interpretation","event_id":"before","scope":SCOPE,
                     "session_id":SESSION,"recorded_at":DATE},bases=[{"event_id":"before"}])
        self.other=self.archive.publish("separate fact",thought_id="other",expected_version=0,
             origin={"kind":"source_interpretation","event_id":"before","scope":SCOPE,
                     "session_id":SESSION,"recorded_at":DATE},bases=[{"event_id":"before"}])

    def test_actual_material_and_reservations_replay_content_and_bases(self):
        seen=[]
        def prepare(engine,event,draft,*,pair_review_sink):
            self.assertFalse(self.store._connection.in_transaction)
            selection=ThoughtSelection(engine.thoughts,scope=SCOPE,session_id=SESSION,
                recorded_as_of=event.recorded_at,capture_bound=True,agent_bound=True,source_time=True,
                lexical_retrieval=engine.retrieval)
            self.assertFalse(selection.permits_capture_event("outside"))
            if event.id=="a":
                self.assertFalse(selection.permits_capture_event("b"))
            head=selection.get("coarse")
            seen.append((head.version,head.text))
            if event.id=="b":
                other=selection.get("other")
                pair_review_sink((Pair(head.id,head.version,other.id,other.version),),
                                 {head.id:head,other.id:other},session_id=SESSION)
            return DeterministicPlan(engine,event,head,draft)

        def rebind(plan,engine):
            return DeterministicPlan(engine,plan.event,plan.current,plan.draft)

        with patch(__package__+".scoped_runtime_factory._require_synthetic"):
            factory=IsolatedScopedFactory(self.engine)
        ready=prepare_batch(self.engine,"batch",self.events,{"a":["refine"],"b":["dependent"]},
            factory.project,prepare,rebind,Reservation.new,publication_slot,lambda:None,
            seed_builder=factory.seed)
        self.assertEqual(seen,[(1,"coarse repeatedly"),(2,"coarse once")])
        self.assertEqual(self.archive.get("coarse"),self.old)

        def receipts(db,key):
            found=db.execute("SELECT source_id FROM eval_receipt WHERE batch_id=? ORDER BY ordinal",(key,)).fetchall()
            return [r[0] for r in found] or None
        def finalize(db,key,members):
            db.executemany("INSERT INTO eval_receipt VALUES(?,?,?)",[(key,e,n) for n,e in enumerate(members)])
            return members
        args=self.engine,ready,publication_slot,lambda *_:None,receipts,finalize
        self.assertEqual(publish_batch(*args),("a","b"))
        self.assertEqual(publish_batch(*args),("a","b"))
        children=[t for t in self.archive.list_thoughts() if t.id not in ("coarse","other")]
        self.assertEqual(len(children),1)
        self.assertEqual(children[0].text,"dependent uses coarse once")
        self.assertTrue(any(b.get("thought_id")=="coarse" and b.get("version")==2
                            for b in children[0].bases))
        with self.store.transaction() as db:
            self.assertEqual([tuple(r) for r in db.execute(
                "SELECT left_id,left_version,right_id,right_version FROM memory_thought_pair_reviews")],
                [("coarse",2,"other",1)])

    def test_serving_or_unspecified_path_cannot_opt_in(self):
        with self.assertRaises((UnsafeProjection,FileNotFoundError)):
            IsolatedScopedFactory(self.engine)


if __name__=="__main__":
    unittest.main()
