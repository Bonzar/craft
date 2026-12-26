import tempfile
import unittest
from pathlib import Path
from recovery import Controller


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/"team.db"
        self.t = 100
        self.c = self.boot()
        self.addCleanup(lambda: self.c.close())

    def boot(self):
        c = Controller(self.path, now=lambda: self.t)
        c.start("d"*64)
        return c

    def ticket(self, who="worker", turn="first"):
        nonce = self.c.reserve(who)["nonce"]
        self.c.bind(nonce,turn)
        self.c.ack(who,turn,nonce)
        return dict(identity=who,turn=turn,nonce=nonce)

    def finish(self, ticket):
        self.c.receipt(**ticket, revision="d"*64,result="ok")

    def recover(self, ticket, **changes):
        self.c.reconcile(**ticket, **(dict(terminal="lost",effects="none",open_job=True,
                                           context_ok=False) | changes))

    def test_all_workers_lost(self):
        self.finish(self.ticket())
        self.finish(self.ticket("reviewer","second"))
        stale = self.ticket("worker","third")
        self.c.close()
        self.t += 601
        self.c = self.boot()
        self.assertEqual(self.c.next()["action"],"reconcile")
        self.recover(stale)
        self.assertEqual(self.c.next()["action"],"backoff")
        self.c.close()
        self.t += 30
        self.c = self.boot()
        self.assertEqual(self.c.next()["job"],"followup")
        with self.assertRaises(ValueError):
            self.c.reserve("worker")
        fresh = self.ticket("other","fourth")
        with self.assertRaises(ValueError):
            self.finish(stale)
        self.finish(fresh)
        self.finish(self.ticket("reviewer","fifth"))
        self.c.close()
        self.c = self.boot()
        self.assertEqual(self.c.next()["action"],"done")
        self.assertEqual(self.c.db.execute("SELECT count(*) FROM history WHERE event='spawn_followup'").fetchone()[0],1)

    def test_retry_budget(self):
        for i in range(3):
            ticket = self.ticket(turn=str(i))
            self.recover(ticket,terminal="failed",context_ok=True)
            if i < 2:
                self.assertEqual(self.c.next()["route"],"resume")
                self.t += 30 * 2**i
        self.assertEqual(self.c.next()["action"],"escalate")

    def test_ack_required(self):
        nonce = self.c.reserve("worker")["nonce"]
        self.c.bind(nonce,"first")
        with self.assertRaises(ValueError):
            self.c.receipt("worker","first",nonce,"d"*64,"ok")

    def test_holds_survive_restart(self):
        for i,fields in enumerate([dict(terminal=t) for t in ("approval","parked","cancelled")]
                                   + [dict(effects="unknown"),dict(effects="committed"),dict(open_job=False)]):
            self.c.close()
            self.path = self.path.with_name(str(i))
            self.c = self.boot()
            self.recover(self.ticket(), **(dict(terminal="timeout") | fields))
            self.c.close()
            self.t += 5000
            self.c = self.boot()
            self.assertEqual(self.c.next()["action"],"hold")
            with self.assertRaises(ValueError):
                self.c.reserve("worker")

    def test_top_manager_done_does_not_close_tail(self):
        from manager import revision
        from watchdog import observe
        from unittest.mock import patch
        self.finish(self.ticket())
        self.finish(self.ticket("reviewer","second"))
        with self.c.db:
            self.c._log("coordinator_reported_done")
        self.c.close()
        with patch("watchdog.revision",return_value="d"*64):
            plan = observe(self.path,now=lambda:self.t)
        self.assertEqual((plan["action"],plan["job"]),("dispatch","followup"))
        self.c = self.boot()
        self.finish(self.ticket("replacement","third"))
        self.finish(self.ticket("independent","fourth"))
        self.c.close()
        for _ in range(2):
            self.assertEqual(observe(self.path)["action"],"idle")
        self.c = self.boot()
        self.assertEqual(self.c.db.execute("SELECT count(*) FROM history WHERE event='taskDone'").fetchone()[0],2)

    def test_empty_claim_of_completion_is_not_done(self):
        self.ticket()
        with self.c.db:
            self.c.db.execute("UPDATE run SET step=4")
        self.assertEqual(self.c.next()["action"], "hold")
