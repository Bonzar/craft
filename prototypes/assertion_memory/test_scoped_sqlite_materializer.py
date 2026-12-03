import json
import sqlite3
import unittest
from dataclasses import dataclass
from types import SimpleNamespace as NS

from .scoped_batch_seed import PhysicalHead, UnsafeProjection
from .scoped_sqlite_materializer import snapshot_material, install_raw_and_sidecars, install_versions

CUTOFF="2026-12-03T10:00:00.000000+00:00"

@dataclass
class Version:
    id: str
    version: int

class MaterializerTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE memory_raw_events(id,session_id,turn_id,prompt,actor,source,scope,recorded_at,metadata);
            CREATE TABLE memory_event_positions(event_id,position);
            CREATE TABLE memory_thought_links(id,source_id,source_version,target_id,target_version,payload);
            CREATE TABLE memory_thought_reuse_checks(thought_id,version,question,frontier,proofs);
            INSERT INTO memory_raw_events VALUES
                ('a','s','t','valid-a','user','src','scope','z1','{}'),
                ('f','foreign','t','foreign data','user','src','other','z2','{}'),
                ('b','s','t','valid-b','user','src','scope','z3','{}');
            INSERT INTO memory_event_positions VALUES('a',3),('b',7),('f',5);
        """)
        self.roots=[Version("a1",2),Version("b1",1)]
        self.versions=[Version("a1",1), *self.roots]
        self.link={"id":"l","source_id":"a1","source_version":2,"target_id":"b1","target_version":1,
                   "created_at":CUTOFF}
        self.context={"scopes":["scope"],"capture_session_id":"s","recorded_as_of":CUTOFF}
        self.p={"context":self.context,"frontier":"visible","checked_at":CUTOFF}
        self.excluded={"context":self.context|{"capture_session_id":"different"},"frontier":"private",
                       "checked_at":CUTOFF}
        self.late={"context":None,"frontier":"future","checked_at":"2026-12-05T10:00:00+00:00"}
        self.selection=NS(capture_event_ids=lambda:("a","b"),list_thoughts=lambda:self.roots,
            links=lambda:[self.link],context=self.context,_question_proofs={
                ("a1",2):[{"question":"allowed","frontier":"private",
                          "proofs":json.dumps([self.p,self.excluded,self.late])},
                         {"question":"never include","frontier":"future","proofs":json.dumps([self.late])}]})

    def snapshot(self, **kw):
        return snapshot_material(self.db,self.selection,[{"id":"a"},{"id":"b"}],self.versions,**kw)

    def test_exact_rows_positions_and_only_disclosed_proofs(self):
        m=self.snapshot()
        self.assertEqual([(r[0],r[1]) for r in m.raws],[(1,"a"),(3,"b")])
        self.assertEqual(m.positions,(("a",3),("b",7)))
        self.assertEqual([p[:4] for p in m.question_proofs],[("a1",2,"allowed","visible")])
        self.assertEqual(json.loads(m.question_proofs[0][4]),[self.p])
        copies=[]
        self.db.execute("DELETE FROM memory_raw_events")
        self.db.execute("DELETE FROM memory_event_positions")
        install_versions(self.db,m,NS(_insert=lambda _,v,activate:copies.append((v,activate))),
                         [PhysicalHead("a1",2,"digest"),PhysicalHead("b1",1,"digest")])
        install_raw_and_sidecars(self.db,m)
        self.assertEqual(copies,[(self.versions[0],False),(self.roots[0],True),(self.roots[1],True)])
        self.assertEqual(self.db.execute("SELECT rowid,id FROM memory_raw_events").fetchall(),[(1,"a"),(3,"b")])
        self.assertEqual(self.db.execute("SELECT source_id,source_version,target_id,target_version "
                                        "FROM memory_thought_links").fetchall(),[("a1",2,"b1",1)])

    def test_hidden_head_cannot_be_promoted(self):
        self.db.execute("BEGIN")
        with self.assertRaisesRegex(UnsafeProjection,"opaque head"):
            install_versions(self.db,self.snapshot(),None,
                             [PhysicalHead("a1",3,"secret"),PhysicalHead("b1",1,"digest")])

    def test_foreign_link_or_budget_refuses_not_truncates(self):
        with self.assertRaisesRegex(UnsafeProjection,"exhausted"):
            self.snapshot(max_rows=2)
        self.link["target_id"]="unknown"
        with self.assertRaisesRegex(UnsafeProjection,"outside exact"):
            self.snapshot()
