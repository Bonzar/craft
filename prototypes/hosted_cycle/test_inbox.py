"""Real processes, isolated sources and a cold Jarvis store. No workers."""
import concurrent.futures
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import intake
from manager import ROOT, Storage


class Inbox(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "repo"
        self.host = self.root / "prototypes/hosted_cycle"
        self.host.mkdir(parents=True)
        for name in ("manager.py", "hosted.py", "intake.py", "watchdog.py",
                     "recovery.py", "control.py", "source.schema.json"):
            shutil.copy(ROOT / "prototypes/hosted_cycle" / name, self.host)
        shutil.copytree(ROOT / "core/jarvis", self.root / "core/jarvis",
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("tests/__init__.py", "tests/test_manifest.py"):
            (self.root / name).parent.mkdir(exist_ok=True)
            shutil.copy(ROOT / name, self.root / name)
        for path in (ROOT / "modules").glob("*/module.toml"):
            dest = self.root / path.relative_to(ROOT)
            dest.parent.mkdir(parents=True)
            shutil.copy(path, dest)
        self.module = self.root / "modules/craft-task/module.toml"
        self.good = self.module.read_text()
        self.store = Storage(self.base / "scratch/maintenance-intake", "test")

    def wake(self, *args):
        code = ("import intake,json,sys; print(json.dumps(intake.transition("
                "sys.argv[1], sys.argv[2], ack=sys.argv[3]=='ack')))")
        command = ["-c", code, *args] if args else ["intake.py"]
        return json.loads(subprocess.check_output([sys.executable, "-B", *command],
                                                  cwd=self.host, timeout=20))

    def records(self):
        return intake.read_queue(self.store)

    def break_dependency(self):
        self.module.write_text(self.good.replace('"craft-sync"', '"missing-dependency"'))

    def test_restart_and_verified_repair(self):
        self.assertFalse((self.base / "scratch").exists())
        self.assertEqual(self.wake()["action"], "idle")
        self.assertEqual(self.records(), {})
        self.break_dependency()
        task = self.wake()
        key = task["id"]
        self.assertEqual(task["hypothesis"], "dependency_mismatch")
        self.assertIn("resolvable", task["verify"])
        self.assertEqual(self.records(), {key: dict(state="queued", task=task)})
        self.assertEqual(self.wake()["action"], "idle")
        token = "a" * 32
        with patch("intake.storage", return_value=self.store):
            with self.assertRaises(ValueError):
                intake.transition(key, token, ack=True)
            self.assertEqual(self.wake(key, token, "claim"), task)
            self.assertEqual(self.wake(key, token, "claim"), task)
            with self.assertRaises(ValueError):
                intake.transition(key, "b"*32, ack=True)
            with self.assertRaises(ValueError):
                intake.transition(key, "b"*32)
        self.assertEqual(self.wake()["action"], "idle")
        for op in ("ack", "ack", "claim"):
            self.assertEqual(self.wake(key, token, op)["action"], "acked")
        self.assertEqual(self.wake()["action"], "idle")
        self.assertEqual(len(self.records()), 1)
        self.module.write_text(self.good)
        self.assertEqual(self.wake()["action"], "idle")
        self.module.write_text(self.good.replace('"craft-sync"', '"another-missing"'))
        self.assertNotEqual(self.wake()["id"], key)
        self.assertEqual(len(self.records()), 2)

    def test_parallel_same_revision_distinct_defects(self):
        self.break_dependency()
        with (self.root / "tests/test_manifest.py").open("a") as stream:
            stream.write("""
class Synthetic(unittest.TestCase):
    def test_bad_parser_expectation(self):
        self.assertEqual(m.parse('slug = "probe"').slug, "wrong")
""")
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: self.wake(), range(4)))
        self.assertCountEqual([r["action"] for r in results], ["triage"]*2 + ["idle"]*2)
        tasks = [r["task"] for r in self.records().values()]
        self.assertEqual(len({t["candidate"]["revision"] for t in tasks}), 1)
        self.assertCountEqual([t["hypothesis"] for t in tasks], list(intake.PROBES))
        self.assertEqual(self.wake()["action"], "idle")

    def test_failed_commit_and_corruption(self):
        with patch("intake.storage", return_value=self.store), patch(
                "intake.dependency_mismatch", return_value=True):
            with patch("jarvis.storage.os.replace", side_effect=OSError):
                self.assertEqual(intake.discover([])["action"], "hold")
            self.assertEqual(self.records(), {})
            task = intake.discover([])
            self.assertEqual(task["action"], "triage")
            with patch("jarvis.storage.os.replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    intake.transition(task["id"], "a"*32)
            self.assertEqual(self.records()[task["id"]]["state"], "queued")
            intake.transition(task["id"], "a"*32)
            with patch("jarvis.storage.os.replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    intake.transition(task["id"], "a"*32, ack=True)
            self.assertEqual(self.records()[task["id"]]["state"], "claimed")
            path = self.store.persistent_dir / intake.QUEUE
            path.write_text("")
            self.assertEqual(intake.discover([])["action"], "hold")
            self.assertEqual(path.read_text(), "")

    def test_unavailable_suite_is_not_a_defect(self):
        (self.root / "tests/test_manifest.py").write_text("raise RuntimeError()")
        self.assertEqual(self.wake()["action"], "hold")
        self.assertEqual(self.records(), {})
