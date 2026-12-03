"""Worker transaction entry guard and receipt use SQLite with native table shape."""
import sqlite3
import unittest
from contextlib import contextmanager
from types import SimpleNamespace as NS

from .scoped_batch_seed import UnsafeProjection
from .scoped_worker_batch import guard_worker_window, finalize_worker_window


class NativeWorkerReceiptTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:",isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE memory_capture_batches(batch_id PRIMARY KEY,state,error_code);
            CREATE TABLE memory_capture_batch_members(batch_id,event_id,ordinal);
            CREATE TABLE jobs(id PRIMARY KEY,status);
            INSERT INTO memory_capture_batches VALUES('staged','dispatching',NULL);
            INSERT INTO memory_capture_batch_members VALUES('staged','a',0),('staged','b',1);
            INSERT INTO jobs VALUES('a','running'),('b','running');
        """)
        self.worker = NS(capture_batch_id="staged",queue=NS(get=self.get,_assert_owned=self.assert_owned))
        self.claims = tuple(NS(job=NS(event_id=k)) for k in ("a","b"))

    @contextmanager
    def writer(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
        except Exception:
            self.db.rollback()
            raise
        else:
            self.db.commit()

    def get(self, identity):
        return NS(status=self.db.execute("SELECT status FROM jobs WHERE id=?",(identity,)).fetchone()[0])

    def assert_owned(self, db, claim):
        assert db is self.db
        if self.get(claim.job.event_id).status != "running":
            raise UnsafeProjection("lease lost")

    def test_worker_cannot_finalize_with_pending_member(self):
        with self.assertRaisesRegex(UnsafeProjection,"unfinished member"):
            with self.writer() as db:
                window=(("a","b"),None,{})
                guard_worker_window(self.worker,db,self.claims,window)
                db.execute("UPDATE jobs SET status='completed' WHERE id='a'")
                finalize_worker_window(self.worker,db,window)
        self.assertEqual(self.get("a").status,"running")

    def test_original_receipt_and_members_finalize_together(self):
        window=(("a","b"),None,{})
        with self.writer() as db:
            guard_worker_window(self.worker,db,self.claims,window)
            db.execute("UPDATE jobs SET status='completed'")
            finalize_worker_window(self.worker,db,window)
        self.assertEqual(self.db.execute("SELECT * FROM memory_capture_batches").fetchall(),
                         [("staged","completed",None)])
        self.assertEqual(self.db.execute("SELECT * FROM memory_capture_batch_members").fetchall(),
                         [("staged","a",0),("staged","b",1)])

    def test_different_membership_never_claimed_as_ours(self):
        self.db.execute("UPDATE memory_capture_batch_members SET ordinal=2 WHERE event_id='a'")
        with self.assertRaisesRegex(UnsafeProjection,"membership changed"):
            with self.writer() as db:
                guard_worker_window(self.worker,db,self.claims,(("a","b"),None,{}))

    def test_unconfirmed_provider_state_cannot_be_reopened(self):
        self.db.execute("UPDATE memory_capture_batches SET state='blocked'")
        with self.assertRaisesRegex(UnsafeProjection,"dispatch fence"):
            with self.writer() as db:
                guard_worker_window(self.worker,db,self.claims,(("a","b"),None,{}))
