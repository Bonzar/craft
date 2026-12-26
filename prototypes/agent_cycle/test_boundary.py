import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cycle import Cycle
from run import Storage, execute, fingerprint


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Storage(Path(folder.name), "synthetic")
        self.c = Cycle(":memory:", now=lambda: 1000)
        self.addCleanup(self.c.close)

    def test_personal_quarantine(self):
        for source in ("today", "calendar", "personal", "inbox", "craft", "permissions",
                       {"name": "demo", "source": "calendar"}, "demo\nprivate"):
            with self.assertRaises(ValueError):
                self.c.open(source)
        self.assertEqual(self.c.events(), [])
        self.assertEqual(self.c.queues(), {})

    def test_patch_and_followup(self):
        c = self.c
        c.open("demo")
        c.finish("demo", c.claim("demo"), "ok")
        with self.assertRaises(ValueError):
            c.patch("apply")
        c.review("demo", "reviewer")
        self.assertEqual(c.queues(), {})
        c.open("manifest")
        c.finish("manifest", c.claim("manifest"), "ok")
        c.review("manifest", "reviewer")
        self.assertEqual(c.queues(), {"followup": "worker"})
        with self.assertRaises(ValueError):
            c.open("followup")
        before = c.events()
        c.patch("apply")
        self.assertEqual(json.loads(c.report())[:-1], before)
        self.assertLess(len(c.report()), len(json.dumps(c.events())))
        c.patch("rollback")
        self.assertEqual(c.report(), json.dumps(c.events()))
        for action in ("apply", "rollback", "change_permissions"):
            with self.assertRaises(ValueError):
                c.patch(action)

    def test_stop_and_stale_review(self):
        self.store.write_json("source.json", "changed")
        self.c.open("demo")
        for command in ("accept", "work"):
            with self.assertRaises(ValueError):
                execute(command, self.c, self.store, fingerprint())
        execute("stop", self.c, self.store, None)
        self.assertEqual(self.c.state("demo"), "cancelled")
        with self.assertRaises(ValueError):
            execute("work", self.c, self.store, None)

    def test_craft_projection(self):
        from projection import create_plan, rows
        args = dict(private=True, dedicated=True, existing=[], uncertain=False)
        from uuid import UUID
        doc = str(UUID(int=1, version=4))
        self.assertEqual(create_plan(doc, **args).count("collections create"), 1)
        for change in (dict(private=False), dict(dedicated=False), dict(existing=["x"]),
                       dict(uncertain=True)):
            with self.assertRaises(ValueError):
                create_plan(doc, **(args | change))
        self.c.open("manifest")
        self.c.finish("manifest", self.c.claim("manifest"), "ok")
        self.c.review("manifest", "reviewer")
        first, second = rows(self.c, fingerprint())
        self.assertEqual(first["dedupe"], second["deps"])
        self.assertEqual(second["state"], "ready")
        self.assertNotIn("taskInfo", first)
        self.assertNotIn("taskInfo", second)

    def test_crash_during_confirmation_is_atomic(self):
        from unittest.mock import patch
        c = self.c
        for job in ("demo", "manifest"):
            c.open(job)
            c.finish(job, c.claim(job), "ok")
            c.review(job, "reviewer")
        c.finish("followup", c.claim("followup"), "ok")
        before = c.events()
        with patch.object(c, "report", side_effect=[c.report(), RuntimeError("crash")]):
            with self.assertRaises(RuntimeError):
                c.confirm()
        self.assertEqual(c.events(), before)
        self.assertEqual(c.queues(), {"followup": "reviewer"})
        c.confirm()
        self.assertEqual(c.queues(), {})
        self.assertEqual(c.events()[-1]["action"], "apply")
        c.patch("rollback")
