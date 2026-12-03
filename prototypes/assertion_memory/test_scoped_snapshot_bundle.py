"""Scoped bundle parity using exact ThoughtSelection and SQLite, no model."""
from dataclasses import asdict
import hashlib
import json
from types import SimpleNamespace as NS
import unittest

from .test_batch_pair_intents import ConnectionStore
from .scoped_snapshot_bundle import read_bundle, ScopedWindow
from .scoped_batch_seed import UnsafeProjection
from .thought_selection import ThoughtSelection
from .thought_store import Thought
from .thought_payload import encode_payload,decode_payload

T0="2026-12-03T10:00:00.000000+00:00"
T1="2026-12-03T10:01:00.000000+00:00"
T2="2026-12-03T10:02:00.000000+00:00"
SCHEMA = """
CREATE TABLE memory_raw_events(id PRIMARY KEY,session_id,turn_id,prompt,actor,source,scope,recorded_at,metadata);
CREATE TABLE memory_event_positions(event_id,position);
CREATE TABLE memory_capture_jobs(id PRIMARY KEY,event_id,status,phase,updated_at,available_at);
CREATE TABLE memory_thought_links(id PRIMARY KEY,source_id,source_version,target_id,target_version,payload);
CREATE TABLE memory_thought_reuse_checks(thought_id,version,question,frontier,proofs);
CREATE TABLE memory_thought_versions(thought_id,version,payload,content_hash,PRIMARY KEY(thought_id,version));
CREATE TABLE memory_thoughts(id PRIMARY KEY,current_version);
"""
LEXICAL=NS()


class Archive:
    def __init__(self):
        import sqlite3
        self.store=ConnectionStore()
        self.store._connection.row_factory=sqlite3.Row
        self.store._connection.executescript(SCHEMA)
        self._source_policy_memo={}

    def get(self,key,number=None):
        with self.store.transaction() as db:
            row = db.execute("SELECT payload FROM memory_thought_versions WHERE thought_id=? "
                "AND version=COALESCE(?,(SELECT current_version FROM memory_thoughts WHERE id=?))",
                (key,number,key)).fetchone()
        return Thought(**decode_payload(row[0])) if row else None

    def links(self, thought_id=None):
        with self.store.transaction() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT payload FROM memory_thought_links")]

    def _insert(self,db,thought,*,activate):
        payload=encode_payload(asdict(thought))
        db.execute("INSERT INTO memory_thought_versions VALUES(?,?,?,?)",(thought.id,thought.version,payload,
                    hashlib.sha256(payload.encode()).hexdigest()))
        if activate:
            db.execute("INSERT OR REPLACE INTO memory_thoughts VALUES(?,?)",(thought.id,thought.version))


def thought(key,version,text,source,*,prior=None, foreign=False):
    scope,session=("outside","outside-session") if foreign else ("memory","s")
    bases=[{"event_id":source}]
    if prior:
        bases.append({"thought_id":key,"version":prior})
    return Thought(id=key,version=version,text=text,question=None,created_at=T0,
                   origin={"event_id":source,"kind":"source_interpretation",
                           "scope":scope,"session_id":session,"recorded_at":T0},
                   bases=bases,metadata={"verification":"accepted"})


def selected(archive,time):
    return ThoughtSelection(archive,scope="memory",session_id="s",recorded_as_of=time,
        capture_bound=True,agent_bound=True,source_time=True,lexical_retrieval=LEXICAL)


class ActualSelectionParity(unittest.TestCase):
    def setUp(self):
        self.base,self.shadow=Archive(),Archive()
        for archive in (self.base,self.shadow):
            self.addCleanup(archive.store._connection.close)
        a=thought("a-card",1,"previous","a")
        updated=thought("a-card",2,"current","a",prior=1)
        link=thought("z-card",1,"linked","a")
        b=thought("b-card",1,"later","b")
        foreign=thought("outside-card",1,"private","foreign",foreign=True)
        with self.base.store.transaction(write=True) as db:
            for rowid,event,session,scope,time in (
                    (2,"a","s","memory",T1),(4,"foreign","outside-session","outside",T0),
                    (6,"b","s","memory",T2)):
                db.execute("INSERT INTO memory_raw_events(rowid,id,session_id,turn_id,prompt,actor,source,scope,"
                    "recorded_at,metadata) VALUES(?,?,?,?,?,'user','fixture',?,?,'{}')",
                    (rowid,event,session,"turn",event,scope,time))
                db.execute("INSERT INTO memory_event_positions VALUES(?,?)",(event,rowid))
                db.execute("INSERT INTO memory_capture_jobs VALUES(?,?,'completed','done',?,?)",
                           (event,event,time,time))
            for row in (a, updated, link,b,foreign):
                self.base._insert(db,row,activate=row is not a)
            for ident,v,target,number,stamp in (("old",1,"z-card",1,T0),
                    ("current",2,"z-card",1,T0),("future",2,"z-card",1,T2),
                    ("foreign",2,"outside-card",1,T0)):
                content={"id":ident,"source_id":"a-card","source_version":v,
                         "target_id":target,"target_version":number,"created_at":stamp}
                db.execute("INSERT INTO memory_thought_links VALUES(?,?,?,?,?,?)",
                           (ident,"a-card",v,target,number,json.dumps(content)))
            for context,label in ((None,"admissible"),({"capture_session_id":"outside-session"},"not admitted")):
                proof={"frontier":label,"checked_at":T0,"context":context}
                db.execute("INSERT INTO memory_thought_reuse_checks VALUES('a-card',2,?,?,?)",
                           (label,label,json.dumps([proof])))
        self.events=(NS(id="a",scope="memory",session_id="s",recorded_at=T1),
                     NS(id="b",scope="memory",session_id="s",recorded_at=T2))

    def test_same_read_bundle_and_frozen_projection_admission_parity(self):
        bundle=read_bundle(self.base,self.events,retrieval=LEXICAL)
        window=ScopedWindow(NS(thoughts=self.shadow),bundle)
        for event,(_,raw),(_,versions) in zip(self.events,bundle.seed.raw_at_event,bundle.seed.versions_at_event):
            window.open_source(event,raw,versions)
            expected,actual=selected(self.base,event.recorded_at),selected(self.shadow,event.recorded_at)
            self.assertEqual(actual.capture_event_ids(),expected.capture_event_ids())
            self.assertEqual(actual.list_thoughts(),expected.list_thoughts())
            self.assertEqual(actual.links(),expected.links())
            self.assertEqual(actual.questions(actual.get("a-card")),["admissible"])
            self.assertEqual(actual.questions(actual.get("a-card")),
                             expected.questions(expected.get("a-card")))
            self.assertIsNone(actual.get("outside-card"))
            self.assertIsNone(actual.get("a-card",1))
            self.assertEqual(self.shadow.get("a-card",1).text,"previous")
            with self.shadow.store.transaction() as db:
                self.assertEqual([r[0] for r in db.execute("SELECT rowid FROM memory_raw_events ORDER BY rowid")],
                                 [2] if event.id=="a" else [2,6])
            self.assertEqual([x["id"] for x in actual.links()],
                             ["current"] if event.id=="a" else ["current","future"])

    def test_external_head_payload_is_never_materialized(self):
        with self.base.store.transaction(write=True) as db:
            hidden=thought("a-card",3,"foreign hidden head","foreign",foreign=True)
            self.base._insert(db,hidden,activate=True)
        bundle=read_bundle(self.base,self.events[:1],retrieval=LEXICAL)
        self.assertNotIn("foreign hidden head",[v.text for v in bundle.views[0].material.versions])
        window=ScopedWindow(NS(thoughts=self.shadow),bundle)
        with self.assertRaisesRegex(UnsafeProjection,"hidden physical"):
            window.open_source(self.events[0],bundle.seed.raw_at_event[0][1],bundle.seed.versions_at_event[0][1])
        self.assertIsNone(self.shadow.get("a-card"))
