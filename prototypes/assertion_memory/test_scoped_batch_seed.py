"""Real SQLite regression for source boundaries and physical head fences."""
import sqlite3
import unittest
from contextlib import contextmanager
from types import SimpleNamespace as NS
from uuid import uuid4

from .scoped_batch_seed import seed_scope, validate_heads, UnsafeProjection

TIMES = tuple(f"2026-12-03T08:00:0{i}.000000+00:00" for i in range(5))


class ScopedBatchSeedTest(unittest.TestCase):
    def setUp(self):
        uri = "file:" + uuid4().hex + "?mode=memory&cache=shared"
        self.db = sqlite3.connect(uri, uri=True, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.writer = sqlite3.connect(uri, uri=True, isolation_level=None)
        self.addCleanup(self.db.close)
        self.addCleanup(self.writer.close)
        self.db.executescript("""
            CREATE TABLE memory_raw_events(id,session_id,scope,recorded_at,prompt,metadata);
            CREATE TABLE memory_capture_jobs(event_id,phase);
            CREATE TABLE memory_thoughts(id,current_version);
            CREATE TABLE memory_thought_versions(thought_id,version,payload,content_hash);
            INSERT INTO memory_thoughts VALUES('thing',2),('summary',1),('foreign',1);
            INSERT INTO memory_thought_versions VALUES
                ('thing',1,'v1','h1'),('thing',2,'LATER','h2'),
                ('summary',1,'s1','sh1'),('foreign',1,'FOREIGN','fh1');
        """)
        events = (("a", "s", "scope", TIMES[1], "A"), ("b", "s", "scope", TIMES[2], "B"),
                  ("late", "s", "scope", TIMES[3], "LATER"),
                  ("outside", "other", "scope", TIMES[0], "FOREIGN"),
                  ("outside-scope", "s", "other", TIMES[0], "FOREIGN"),
                  ("excluded", "s", "scope", TIMES[0], "EXCLUDED"))
        for event in events:
            self.db.execute("INSERT INTO memory_raw_events VALUES(?,?,?,?,?,?)", (*event,"{}"))
            self.db.execute("INSERT INTO memory_capture_jobs VALUES(?,?)",
                            (event[0], "excluded" if event[0]=="excluded" else "done"))
        self.events = [NS(id=k, scope="scope", session_id="s", recorded_at=TIMES[i])
                       for i, k in ((1, "a"), (2, "b"))]
        self.v1 = NS(id="thing", version=1, text="v1", origin={"event_id":"a"},
                     bases=[{"event_id":"a"}])
        self.summary = NS(id="summary",version=1,text="summary",origin={"event_id":"b"},
                          bases=[{"thought_id":"thing","version":1}])
        self.canonical = NS(store=NS(transaction=self.transaction))

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN")
        try:
            yield self.db
        finally:
            self.db.rollback()

    def selection(self, canonical, **kw):
        assert canonical is self.canonical
        assert kw["scope"] == "scope" and kw["session_id"] == "s"
        assert kw["capture_bound"] and kw["source_time"] and kw["agent_bound"]
        cutoff = kw["recorded_as_of"]
        return NS(capture_event_ids=lambda: ["a"] if cutoff == TIMES[1] else ["a","b"],
                  list_thoughts=lambda: [self.v1] if cutoff == TIMES[1] else [self.summary],
                  _node=lambda key: {("thing",1):self.v1}.get(key),
                  _eligible=lambda r, _: r is self.v1 or r is self.summary)

    def seed(self, **kw):
        return seed_scope(self.canonical,self.events,selection_factory=self.selection,**kw)

    def test_per_event_cohort_and_exact_transitive_version(self):
        seed = self.seed()
        self.assertEqual([[r["id"] for r in rows] for _, rows in seed.raw_at_event],
                         [["a"], ["a", "b"]])
        self.assertEqual([[(v.id,v.version) for v in rows] for _,rows in seed.versions_at_event],
                         [[("thing",1)], [("summary",1),("thing",1)]])
        self.assertEqual([(x.id,x.version,x.digest) for x in seed.physical_heads],
                         [("summary",1,"sh1"),("thing",2,"h2")])
        self.assertNotIn("FOREIGN",repr(seed))
        self.assertNotIn("LATER",repr(seed))
        validate_heads(self.db,seed)

    def test_concurrent_physical_change_not_masked_by_unchanged_historical_view(self):
        seed = self.seed()
        self.writer.execute("INSERT INTO memory_thought_versions VALUES('thing',3,'other','h3')")
        self.writer.execute("UPDATE memory_thoughts SET current_version=3 WHERE id='thing'")
        with self.assertRaisesRegex(UnsafeProjection,"canonical head changed"):
            validate_heads(self.db,seed)

    def test_same_version_digest_mutation_is_detected(self):
        seed = self.seed()
        self.writer.execute("UPDATE memory_thought_versions SET content_hash='wrong' "
                            "WHERE thought_id='thing' AND version=2")
        with self.assertRaises(UnsafeProjection):
            validate_heads(self.db,seed)

    def test_limits_reject_instead_of_truncating(self):
        for kwargs in ({"max_events":1},{"max_raw":1},{"max_versions":1},{"max_bytes":2}):
            with self.subTest(kwargs=kwargs), self.assertRaises(UnsafeProjection):
                self.seed(**kwargs)

    def test_mixed_cohort_and_reverse_order_are_rejected(self):
        self.events.reverse()
        with self.assertRaisesRegex(UnsafeProjection,"order"):
            self.seed()
        self.events[0].scope="other"
        with self.assertRaisesRegex(UnsafeProjection,"mixed"):
            self.seed()

    def test_foreign_pinned_dependency_fails_closed(self):
        self.v1.bases=[{"event_id":"outside"}]
        with self.assertRaisesRegex(UnsafeProjection,"outside source boundary"):
            self.seed()
