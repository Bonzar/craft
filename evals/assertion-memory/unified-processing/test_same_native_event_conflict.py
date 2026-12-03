"""One native raw event, two reviewed drafts; exact real store conflict regression."""
from dataclasses import dataclass,replace
from types import SimpleNamespace as NS
from unittest.mock import patch
import unittest

from prototypes.assertion_memory.atomic_batch_reservations import Reservation, publication_slot
from prototypes.assertion_memory.queue import CaptureQueue
from prototypes.assertion_memory.scoped_batch_coordinator import prepare_batch, publish_batch
from prototypes.assertion_memory.scoped_runtime_factory import IsolatedScopedFactory
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_engine import ThoughtEngine
from prototypes.assertion_memory.thought_selection import ThoughtSelection
from prototypes.assertion_memory.thought_store import ThoughtConflict, ThoughtStore

SESSION="autocapture-fictional-same-event-conflict"
SCOPE=SESSION
DAY0="2026-12-03T10:00:00.000000+00:00"
DAY1="2026-12-03T10:01:00.000000+00:00"
BATCH="a"*64
EVENT="raw-batch"
HEAD="thought-a"


@dataclass(frozen=True)
class ScriptedReview:
    engine: object
    event: object
    selected: object
    action: str

    def commit(self):
        archive=self.engine.thoughts
        origin={"kind":"source_interpretation","event_id":self.event.id,"session_id":SESSION,
                "scope":SCOPE,"recorded_at":self.event.recorded_at}
        sources=[{"event_id":self.event.id},{"thought_id":HEAD,"version":self.selected.version}]
        if self.action=="refine":
            return archive.publish("The evening grind was coarse once.",
                origin=origin,bases=sources,thought_id=HEAD,expected_version=1)
        if self.action=="compare":
            # This historical pin is explicit in the deterministic fixture;
            # it is not an agent-facing permission to read arbitrary archives.
            old=archive.get(HEAD,1)
            if self.selected.version>1:
                sources.append({"thought_id":HEAD,"version":1,
                                "observed_head_version":self.selected.version,"meaning":old.text})
            return archive.publish("Current finding: "+self.selected.text+
                " Historical account: "+old.text,origin=origin,bases=sources)
        raise AssertionError(self.action)


class SameNativeEventConflict(unittest.TestCase):
    def setUp(self):
        self.store=MemoryStore(":memory:")
        self.addCleanup(self.store.close)
        CaptureQueue(self.store)
        self.archive=ThoughtStore(self.store)
        self.engine=ThoughtEngine(self.archive,None)
        self.event=NS(id=EVENT,scope=SCOPE,session_id=SESSION,recorded_at=DAY1)
        with self.store.transaction(write=True) as c:
            for n,key,text,stamp in ((1,"raw-before","Coarse repeatedly.",DAY0),
                                      (3,EVENT,"Once, not repeatedly; compare the report.",DAY1)):
                c.execute("INSERT INTO memory_raw_events(rowid,id,session_id,turn_id,prompt,actor,source,scope,recorded_at,metadata) "
                    "VALUES(?,?,?,'turn',?,'user','fixture',?,?,'{}')",(n,key,SESSION,text,SCOPE,stamp))
                c.execute("INSERT INTO memory_event_positions VALUES(?,?)",(key,n))
                c.execute("INSERT INTO memory_capture_jobs(id,event_id,status,phase,updated_at,available_at) "
                    "VALUES(?,?,'completed','done',?,?)",(key,key,stamp,stamp))
            c.execute("CREATE TABLE receipts(batch_id,source_id PRIMARY KEY,ordinal)")
        self.old=self.archive.publish("The evening grind was coarse repeatedly.",
            thought_id=HEAD,expected_version=0,bases=[{"event_id":"raw-before"}],
            origin={"kind":"source_interpretation","event_id":"raw-before","session_id":SESSION,
                    "scope":SCOPE,"recorded_at":DAY0})

    def prepare(self, engine, event, action, *, pair_review_sink=None):
        selection=ThoughtSelection(engine.thoughts,scope=SCOPE,session_id=SESSION,
            recorded_as_of=event.recorded_at,capture_bound=True,agent_bound=True,source_time=True,
            lexical_retrieval=engine.retrieval)
        head=selection.get(HEAD)
        if head.version>1:
            self.assertIsNone(selection.get(HEAD,1))  # fresh current lookup never exposes archive
            self.assertEqual(engine.thoughts.get(HEAD,1),self.old)
        return ScriptedReview(engine,event,head,action)

    def test_same_receipt_subdrafts_rollback_stale_then_keep_v2_and_explicit_v1(self):
        # Old simultaneous preparation reads A v1 twice. Real ThoughtStore
        # rejects the second write once the first creates v2 in this transaction.
        old=[self.prepare(self.engine,self.event,d) for d in ("refine","compare")]
        self.assertEqual([p.selected.version for p in old],[1,1])
        with self.assertRaisesRegex(ThoughtConflict,"basis head changed"):
            with self.store.transaction(write=True):
                old[0].commit()
                old[1].commit()
        self.assertEqual(self.archive.list_thoughts(),[self.old])

        seen=[]
        def prepare(engine,event,action,**kw):
            plan=self.prepare(engine,event,action,**kw)
            seen.append((event.id,plan.selected.version,plan.selected.text))
            return plan
        with patch("prototypes.assertion_memory.scoped_runtime_factory._require_synthetic"):
            factory=IsolatedScopedFactory(self.engine)
        batch=prepare_batch(self.engine,BATCH,[self.event],{EVENT:["refine","compare"]},
            factory.project,prepare,lambda p,e:replace(p,engine=e),Reservation.new,
            publication_slot,lambda:None,seed_builder=factory.seed)
        self.assertEqual(seen,[(EVENT,1,self.old.text),(EVENT,2,"The evening grind was coarse once.")])
        self.assertEqual([step.source_id for _,step in batch.steps],[EVENT,EVENT])
        self.assertEqual(self.archive.list_thoughts(),[self.old])

        def completed(c,key):
            ids=c.execute("SELECT source_id FROM receipts WHERE batch_id=? ORDER BY ordinal",(key,)).fetchall()
            return tuple(x[0] for x in ids) if ids else None
        def finalize(c,key,ids):
            c.executemany("INSERT INTO receipts VALUES(?,?,?)",[(key,event,n) for n,event in enumerate(ids)])
            return ids
        args=self.engine,batch,publication_slot,lambda *_:None,completed,finalize
        self.assertEqual(publish_batch(*args),(EVENT,))
        self.assertEqual(publish_batch(*args),(EVENT,))
        self.assertEqual(self.archive.get(HEAD).version,2)
        self.assertEqual(self.archive.get(HEAD,1),self.old)
        children=[row for row in self.archive.list_thoughts() if row.id!=HEAD]
        self.assertEqual(len(children),1)
        self.assertIn("Current finding: The evening grind was coarse once.",children[0].text)
        self.assertIn("Historical account: "+self.old.text,children[0].text)
        self.assertEqual([b["version"] for b in children[0].bases if b.get("thought_id")==HEAD],[2,1])


if __name__=="__main__":
    unittest.main()
