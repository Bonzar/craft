import unittest
from dataclasses import replace
from unittest.mock import Mock

from control import Observation, Stop, TestControl as Control
from manager import revision
from recovery import Controller
from test_cold_start import Fake


class Boundary(unittest.TestCase):
    def setUp(self):
        self.time = 1000
        self.db = Controller(":memory:", now=lambda: self.time)
        self.addCleanup(self.db.close)
        self.db.start(revision())
        self.transport = Fake()
        self.control = Control(self.db, self.transport)
        self.task = self.control.reserve()
        self.body = dict(nonce=self.task.nonce, revision=self.task.revision)
        self.start = Observation("worker", "turn", "turn/started", "inProgress", self.body)
        self.ack = replace(self.start, method="ack")
        self.final = replace(self.start, method="turn/completed", status="completed",
                             body=dict(self.body, result="ok"))

    def send(self, event):
        self.transport.event = event
        self.control.poll()

    def reject(self, event):
        with self.assertRaises(ValueError):
            self.send(event)
        self.assertEqual(self.db._run()["step"], 0)

    def test_roster_and_legacy_state(self):
        with self.assertRaises(ValueError):
            Control(self.db, None)
        for actor in ("worker", "operator", "another"):
            other = Fake()
            other.reviewer = actor
            with self.assertRaises(ValueError):
                Control(self.db, other)
        self.db.db.execute("DROP TABLE test_roster")
        with self.assertRaises(ValueError):
            Control(self.db, Fake())

    def test_no_agent_stop_or_control_fields(self):
        for event in (Stop("worker"), Stop("reviewer"), {"operator": "operator"},
                      replace(self.start, method="stop"), replace(self.start, thread="reviewer")):
            self.reject(event)
        self.send(self.start)
        self.send(self.ack)
        for key in ("identity", "observer", "evidence", "stop", "lease", "role"):
            self.reject(replace(self.final, body={**self.final.body, key: "operator"}))
        self.send(Stop("operator"))
        self.reject(self.final)
        self.assertEqual(self.db.next()["action"], "stopped")

    def test_requires_independent_check_and_reviewer(self):
        self.reject(self.ack)
        self.send(self.start)
        self.reject(self.final)
        self.send(self.ack)
        for change in (dict(status="failed"), dict(turn="other"), dict(thread="operator"),
                       dict(body=dict(self.final.body, nonce="other")),
                       dict(body=dict(self.final.body, revision="0"*64))):
            self.reject(replace(self.final, **change))
        self.transport.verified = False
        self.reject(self.final)
        self.transport.verify = Mock(return_value=True)
        self.send(self.final)
        self.transport.verify.assert_called_once_with(self.task, "worker", "turn")
        self.assertEqual(self.db.next()["role"], "reviewer")
        task = self.control.reserve()
        with self.assertRaises(ValueError):
            self.send(replace(self.start, body=dict(self.body, nonce=task.nonce)))
        with self.assertRaises(ValueError):
            self.send(self.final)
        self.assertEqual(self.db._run()["step"], 1)

    def test_freshness_and_expiry_during_verification(self):
        self.time = 999
        self.reject(self.start)
        self.time = 1000
        self.send(self.start)
        self.send(self.ack)
        def verify(*args):
            self.time = self.task.deadline
            return True
        self.transport.verify = verify
        self.reject(self.final)
        self.assertEqual(self.db.next()["action"], "reconcile")
        self.reject(self.ack)
        self.send(Stop("operator"))
        self.assertEqual(self.db.next()["action"], "stopped")

    def test_external_stop_during_verification(self):
        self.send(self.start)
        self.send(self.ack)

        def verify(*args):
            self.send(Stop("operator"))
            return True

        self.transport.verify = verify
        self.reject(self.final)
        self.assertEqual(self.db.next()["action"], "stopped")
