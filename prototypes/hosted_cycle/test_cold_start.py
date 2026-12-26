"""Each synthetic control wake runs in a new interpreter."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from control import Observation, Stop, TestControl
from manager import Storage, revision
from recovery import Controller
from watchdog import tick


class Fake:
    operator, worker, reviewer = "operator", "worker", "reviewer"
    verified = True

    def receive(self):
        return self.event

    def verify(self, assignment, thread, turn):
        return self.verified


def wake(folder, index):
    store = Storage(folder, "maintenance-system-smoke")
    if index == 0:
        store.write_json("binding.json", dict(channel="hosted", coordinator="root/test"))
    ledger = Controller(store.path("manager.sqlite"))
    try:
        ledger.start(revision())
        gateway = Fake()
        control = TestControl(ledger, gateway)
        if index == 16:
            gateway.event = Stop(gateway.operator)
            control.poll()
            return
        if index % 4 == 0:
            control.reserve()
            return
        plan = ledger.next()
        body = dict(nonce=plan["nonce"], revision=plan["revision"])
        method = ("", "turn/started", "ack", "turn/completed")[index % 4]
        if index % 4 == 3:
            body["result"] = "ok"
        gateway.event = Observation(plan["role"], f"turn-{index // 4}", method,
                                    "completed" if "result" in body else "inProgress", body)
        control.poll()
    finally:
        ledger.close()


class ColdStart(unittest.TestCase):
    def test_independent_process_wakes_after_manager_exit(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder, patch(
                "watchdog.Storage", lambda root, team: Storage(folder, team)):
            def observe():
                return tick(["system-smoke"])["system-smoke"]

            for index in range(17):
                subprocess.run([sys.executable, "-B", "-c",
                                "import sys, test_cold_start as t; t.wake(sys.argv[1], int(sys.argv[2]))",
                                folder, str(index)], cwd=Path(__file__).parent, check=True, timeout=15)
                if index in (3, 7, 11):
                    self.assertEqual(observe()["action"], "dispatch")
                    self.assertEqual(observe()["job"], "manifest" if index == 3 else "followup")
                if index == 15:
                    self.assertEqual(observe()["action"], "idle")
                    self.assertEqual(observe()["action"], "idle")
            self.assertEqual(observe()["action"], "stopped")

    def test_cli_cannot_operate_either_channel(self):
        from unittest.mock import patch
        import manager
        with patch("manager.Storage") as storage:
            for channel in ("native", "hosted"):
                for cmd in "init reserve bind ack receipt reconcile stop next events".split():
                    args = ["manager.py", channel, cmd, "--team", "system-test",
                            "--coordinator", "root/test", "--actor", "fixture-replacement"]
                    with patch.object(sys, "argv", args), self.assertRaisesRegex(SystemExit, "hold"):
                        manager.main()
            storage.assert_not_called()
