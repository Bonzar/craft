import sqlite3
import unittest
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace as NS

from .scoped_advancing_material import AdvancingMaterial, job_slice
from .scoped_batch_seed import PhysicalHead, UnsafeProjection
from .scoped_sqlite_materializer import Material
from .test_batch_pair_intents import ConnectionStore
from .queue import CaptureQueue

@dataclass(frozen=True)
class Version:
    id: str
    version: int
    text: str

SCHEMA = """
CREATE TABLE memory_raw_events(id,session_id,turn_id,prompt,actor,source,scope,recorded_at,metadata);
CREATE TABLE memory_event_positions(event_id,position);
CREATE TABLE memory_capture_jobs(id,event_id,status,phase,updated_at,available_at,lease_token,error);
CREATE TABLE memory_thought_links(id,source_id,source_version,target_id,target_version,payload);
CREATE TABLE memory_thought_reuse_checks(thought_id,version,question,frontier,proofs);
CREATE TABLE versions(id,version,text,PRIMARY KEY(id,version));
CREATE TABLE heads(id PRIMARY KEY,version);
"""

def raw(i,key,session="scope-session"):
    return (i,key,session,"turn",key,"user","source","scope","clock","{}")

class Tests(unittest.TestCase):
    def setUp(self):
        self.canon,self.shadow=ConnectionStore(),ConnectionStore()
        for store in (self.canon,self.shadow):
            self.addCleanup(store._connection.close)
            store._connection.executescript(SCHEMA)
        with self.canon.transaction(write=True) as db:
            db.executemany("INSERT INTO memory_capture_jobs VALUES(?,?,?,?,?,?,?,?)",[
                ("a","a","completed","done","clock","clock","PRIVATE-LEASE","PRIVATE-ERROR"),
                ("b","b","running","source","clock","clock","PRIVATE-LEASE",None),
                ("never","never","waiting_origin","source","clock","clock",None,None)])
        self.v1=Version("t",1,"coarse repeatedly")
        self.v2=Version("t",2,"coarse once")
        self.guard=(PhysicalHead("t",1,"digest"),)
        self.m1=Material((raw(1,"a"),),(("a",1),),(),(),(self.v1,),(("t",1),))
        self.m2=Material((raw(1,"a"),raw(4,"b")),(("a",1),("b",3)),(),(),
                         (self.v1,),(("t",1),))
        self.db=self.shadow._connection

        def get(key,version=None):
            if version is None:
                head=self.db.execute("SELECT version FROM heads WHERE id=?",(key,)).fetchone()
                if head is None:
                    return None
                version=head[0]
            row=self.db.execute("SELECT id,version,text FROM versions WHERE id=? AND version=?",
                                (key,version)).fetchone()
            return None if row is None else Version(*row)

        def insert(db,v,*,activate):
            db.execute("INSERT INTO versions VALUES (?,?,?)",(v.id,v.version,v.text))
            if activate:
                db.execute("INSERT OR REPLACE INTO heads VALUES (?,?)",(v.id,v.version))

        self.thoughts=NS(store=self.shadow,get=get,_insert=insert)
        self.view=AdvancingMaterial(self.thoughts)

    def open(self,material,guard=None):
        with self.canon.transaction() as db:
            jobs=job_slice(db,material)
        self.view.open(material,jobs,self.guard if guard is None else guard)

    def test_later_slice_retains_previous_projected_change_without_later_raw_early(self):
        self.open(self.m1)
        self.assertEqual(self.db.execute("SELECT id FROM memory_raw_events").fetchall(),[("a",)])
        with self.shadow.transaction(write=True) as db:
            self.thoughts._insert(db,self.v2,activate=True)
        self.open(self.m2)
        self.assertEqual(self.thoughts.get("t"),self.v2)
        self.assertEqual(self.thoughts.get("t",1),self.v1)
        self.assertEqual(self.db.execute("SELECT rowid,id FROM memory_raw_events").fetchall(),[(1,"a"),(4,"b")])
        self.assertEqual(self.db.execute(
            "SELECT id,status,phase,lease_token,error FROM memory_capture_jobs ORDER BY id").fetchall(),
            [("a","completed","done",None,None),("b","running","source",None,None)])

    def test_hidden_head_cannot_advance_existing_projected_root(self):
        self.open(self.m1)
        with self.assertRaisesRegex(UnsafeProjection,"hidden physical"):
            self.open(self.m2,(PhysicalHead("t",2,"hidden"),))
        self.assertEqual(self.db.execute("SELECT id FROM memory_raw_events").fetchall(),[("a",)])

    def test_ordinary_context_reads_original_positions_and_source_window(self):
        self.open(self.m1)
        self.db.row_factory=sqlite3.Row
        queue=NS(store=self.shadow)
        self.assertEqual([event.id for event in CaptureQueue.context_events(queue,"a")],["a"])
        self.open(self.m2)
        self.assertEqual([event.id for event in CaptureQueue.context_events(queue,"b")],["a","b"])
        self.assertEqual([event.id for event in CaptureQueue.context_events(queue,"a")],["a"])

    def test_missing_job_or_changed_overlapping_raw_aborts_transaction(self):
        self.open(self.m1)
        changed=Material((raw(1,"a","foreign"),raw(4,"b")),self.m2.positions,(),(),
                         self.m2.versions,self.m2.roots)
        with self.assertRaisesRegex(UnsafeProjection,"overlapping"):
            self.open(changed)
        self.canon._connection.execute("DELETE FROM memory_capture_jobs WHERE id='b'")
        with self.assertRaisesRegex(UnsafeProjection,"one exact capture job"):
            self.open(self.m2)
        self.assertEqual(self.db.execute("SELECT id FROM memory_raw_events").fetchall(),[("a",)])
