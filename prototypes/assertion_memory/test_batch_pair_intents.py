"""Real SQLite transactional regression for deferred duplicate-review intent."""
import sqlite3
import unittest
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace

from .batch_pair_intents import PreparedPairReviews
from .processing_duplicates import Pair, PairReviewQueue


@dataclass(frozen=True)
class Head:
    id: str
    version: int
    bases: tuple


class ConnectionStore:
    """SQLite transaction contract used by PairReviewQueue; no app/model mocks."""
    def __init__(self):
        self._connection = sqlite3.connect(":memory:", isolation_level=None)
        self._writing = False

    @contextmanager
    def transaction(self, *, write=False):
        c = self._connection
        outer = not c.in_transaction
        if outer:
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self._writing = write
        elif write and not self._writing:
            raise RuntimeError("write within read transaction")
        if not outer:
            c.execute("SAVEPOINT inner")
        try:
            yield c
        except BaseException:
            if outer:
                c.rollback()
            else:
                c.execute("ROLLBACK TO inner")
                c.execute("RELEASE inner")
            raise
        else:
            if outer:
                c.commit()
            else:
                c.execute("RELEASE inner")
        finally:
            if outer:
                self._writing = False


class PairIntentsTest(unittest.TestCase):
    def setUp(self):
        self.store = ConnectionStore()
        self.addCleanup(self.store._connection.close)
        PairReviewQueue(self.store)
        self.heads = {"a": Head("a", 1, ("one",)), "b": Head("b", 2, ("two",))}
        self.canonical = SimpleNamespace(store=self.store, get=self.heads.get)
        self.intent = PreparedPairReviews("synthetic-session")
        self.pair = Pair("a", 1, "b", 2)

    def rows(self):
        return self.store._connection.execute(
            "SELECT left_id,left_version,right_id,right_version,session_id "
            "FROM memory_thought_pair_reviews"
        ).fetchall()

    def stage(self):
        self.intent((self.pair,), self.heads, session_id="synthetic-session")

    def test_preparation_is_read_only_and_replay_joins_rollback(self):
        self.stage()
        self.assertEqual(self.rows(), [])
        with self.assertRaisesRegex(RuntimeError, "later batch member rejected"):
            with self.store.transaction(write=True):
                self.assertEqual(self.intent.publish(self.canonical), 1)
                self.assertEqual(self.rows(), [("a", 1, "b", 2, "synthetic-session")])
                raise RuntimeError("later batch member rejected")
        self.assertEqual(self.rows(), [])
        with self.store.transaction(write=True):
            self.assertEqual(self.intent.publish(self.canonical), 1)
            self.assertEqual(self.intent.publish(self.canonical), 0)
        self.assertEqual(len(self.rows()), 1)

    def test_equal_numeric_version_different_basis_is_stale(self):
        self.stage()
        self.heads["a"] = Head("a", 1, ("changed",))
        with self.store.transaction(write=True):
            self.assertEqual(self.intent.publish(self.canonical), 0)
        self.assertEqual(self.rows(), [])

    def test_prior_member_promoted_head_is_not_relabelled(self):
        self.stage()
        self.heads["a"] = Head("a", 2, ("updated",))
        with self.store.transaction(write=True):
            self.assertEqual(self.intent.publish(self.canonical), 0)
        self.assertEqual(self.rows(), [])

    def test_unadmitted_pair_or_session_never_stages(self):
        with self.assertRaises(ValueError):
            self.intent((self.pair,), self.heads, session_id="different-session")
        with self.assertRaises(ValueError):
            self.intent((Pair("a", 1, "b", 1),), self.heads, session_id="synthetic-session")
        self.assertEqual(self.rows(), [])

    def test_write_transaction_required(self):
        self.stage()
        with self.assertRaisesRegex(RuntimeError, "enclosing assertion write"):
            self.intent.publish(self.canonical)
        with self.store.transaction():
            with self.assertRaisesRegex(RuntimeError, "enclosing assertion write"):
                self.intent.publish(self.canonical)
        self.assertEqual(self.rows(), [])
