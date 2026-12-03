"""Deterministic SQLite test of native conflict, rereview, and original receipts."""
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace as NS
import unittest

from .processing_duplicates import Pair, PairReviewQueue
from .scoped_batch_coordinator import prepare_batch, publish_batch
from .scoped_batch_seed import PhysicalHead, ScopedSeed, UnsafeProjection, validate_heads
from .test_batch_pair_intents import ConnectionStore


class Plan:
    def __init__(self, store, pre, result, after):
        self.store, self.pre, self.result, self.after = store, pre, result, after

    def commit(self):
        with self.store.transaction(write=True) as db:
            row = db.execute("SELECT current_version FROM memory_thoughts WHERE id='t'").fetchone()
            if row[0] != self.pre:
                raise UnsafeProjection("actual conflict")
            self.after(db)
            return self.result


class NativeReplayTest(unittest.TestCase):
    def setUp(self):
        self.live, self.projected = ConnectionStore(), ConnectionStore()
        for store in (self.live,self.projected):
            self.addCleanup(store._connection.close)
            with store.transaction(write=True) as db:
                db.execute("CREATE TABLE memory_thoughts(id PRIMARY KEY,current_version)")
                db.execute("CREATE TABLE memory_thought_versions(thought_id,version,content_hash)")
                db.execute("INSERT INTO memory_thoughts VALUES('t',1)")
                db.execute("INSERT INTO memory_thought_versions VALUES('t',1,'coarse repeated')")
                db.execute("CREATE TABLE published(id PRIMARY KEY,text,version)")
                db.execute("CREATE TABLE receipt(batch,source PRIMARY KEY,ordinal)")
            PairReviewQueue(store)

        def canon(store):
            def get(key):
                row = store._connection.execute("SELECT current_version FROM memory_thoughts WHERE id=?",(key,)).fetchone()
                if key == "u":
                    return NS(id="u",version=1)
                return None if row is None else NS(id=key,version=row[0])
            return NS(store=store,thoughts=NS(store=store,get=get),retrieval=None)

        self.canonical, self.projection = canon(self.live), canon(self.projected)
        self.events = [NS(id=i,session_id="one") for i in ("a","b")]
        self.members = ("a","b")
        self.drafts = {"a":["refinement"],"b":["dependent"]}
        self.seed = ScopedSeed((("a",("a",)),("b",("a","b"))),
                               (("a",()),("b",())),(PhysicalHead("t",1,"coarse repeated"),))
        self.seen = []

    @contextmanager
    def project(self):
        def open_source(event, raw, versions):
            self.assertNotIn("late",raw)
            self.assertEqual(event.id,raw[-1])
        yield NS(engine=self.projection,open_source=open_source)

    def prepare(self, engine, event, draft, *, pair_review_sink):
        self.assertFalse(self.live._connection.in_transaction)
        version = engine.thoughts.get("t").version
        actual = engine.store._connection.execute(
            "SELECT content_hash FROM memory_thought_versions WHERE thought_id='t' AND version=?",
            (version,)).fetchone()[0]
        self.seen.append((event.id,version,actual))
        if draft == "refinement":
            def write(db):
                db.execute("INSERT INTO memory_thought_versions VALUES('t',2,'coarse once')")
                db.execute("UPDATE memory_thoughts SET current_version=2 WHERE id='t'")
            return Plan(engine.store,version,("t",2),write)
        pair_review_sink((Pair("t",version,"u",1),),
            {"t":engine.thoughts.get("t"),"u":engine.thoughts.get("u")},session_id=event.session_id)
        return Plan(engine.store,version,("child",actual),lambda db: db.execute(
            "INSERT INTO published VALUES('child',?,?)",(actual,version)))

    def prepared(self):
        def rebind(plan, engine):
            return Plan(engine.store,plan.pre,plan.result,plan.after)
        return prepare_batch(self.canonical,"native",self.events,self.drafts,self.project,self.prepare,
                             rebind,object,lambda _:nullcontext(),lambda:None,
                             seed_builder=lambda *_, **kw:self.seed)

    def replay(self, reviewed, *, fail=False):
        def owned(db,batch_id,members):
            self.assertTrue(db.in_transaction)
            self.assertEqual((batch_id,members),("native",self.members))

        def completed(db,batch_id):
            return db.execute("SELECT source FROM receipt WHERE batch=? ORDER BY ordinal",
                              (batch_id,)).fetchall() or None

        def read_completed(db,batch):
            rows=completed(db,batch)
            return tuple(row[0] for row in rows) if rows else None

        def finalize(db,batch,members):
            db.executemany("INSERT INTO receipt VALUES(?,?,?)",
                           ((batch,member,n) for n,member in enumerate(members)))
            if fail:
                raise RuntimeError("late member rejection")
            return members

        return publish_batch(self.canonical,reviewed,lambda _: nullcontext(),owned,read_completed,finalize)

    def test_old_plan_fails_then_new_review_uses_v2_without_duplicates(self):
        noop=lambda *_, **kw:None
        first=self.prepare(self.canonical,self.events[0],"refinement",pair_review_sink=noop)
        stale=self.prepare(self.canonical,self.events[1],"dependent",pair_review_sink=noop)
        with self.assertRaisesRegex(UnsafeProjection,"actual conflict"):
            with self.live.transaction(write=True):
                first.commit()
                stale.commit()
        self.assertEqual(self.canonical.thoughts.get("t").version,1)
        reviewed=self.prepared()
        self.assertEqual(self.seen[-2:],[("a",1,"coarse repeated"),("b",2,"coarse once")])
        self.assertEqual(self.replay(reviewed),self.members)
        self.assertEqual(self.replay(reviewed),self.members)
        self.assertEqual(self.live._connection.execute("SELECT text,version FROM published").fetchall(),
                         [("coarse once",2)])
        self.assertEqual(self.live._connection.execute(
            "SELECT left_version FROM memory_thought_pair_reviews").fetchall(),[(2,)])

    def test_external_physical_change_aborts_without_queue_or_receipts(self):
        reviewed=self.prepared()
        self.live._connection.execute("UPDATE memory_thought_versions SET content_hash='external'")
        with self.assertRaisesRegex(UnsafeProjection,"canonical head changed"):
            self.replay(reviewed)
        self.assertEqual(self.live._connection.execute("SELECT * FROM receipt").fetchall(),[])
        self.assertEqual(self.live._connection.execute(
            "SELECT * FROM memory_thought_pair_reviews").fetchall(),[])

    def test_later_exception_rolls_back_pair_semantics_and_receipts(self):
        reviewed=self.prepared()
        with self.assertRaisesRegex(RuntimeError,"late member rejection"):
            self.replay(reviewed,fail=True)
        self.assertEqual(self.canonical.thoughts.get("t").version,1)
        for table in ("published","receipt","memory_thought_pair_reviews"):
            self.assertEqual(self.live._connection.execute(f"SELECT * FROM {table}").fetchall(),[])
        self.assertEqual(self.replay(reviewed),self.members)
