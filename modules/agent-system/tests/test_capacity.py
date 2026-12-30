import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

MODULE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MODULE / "lib"))
from capacity import assess, capacity, _read


class QuotaTests(unittest.TestCase):
    def setUp(self):
        self.window = {"windowDurationMins": 60, "usedPercent": 13, "resetsAt": 5400}
        self.data = {"rateLimits": {"primary": self.window}, "ordinaryUsageAllowed": True}

    def test_same_balance_different_pace(self):
        self.assertEqual(assess(self.data, 3600)["status"], "estimate")
        self.assertEqual(assess(self.data, 2000)["status"], "hold")
        self.window["usedPercent"] = 40
        self.assertEqual(assess(self.data, 3600)["status"], "hold")

    def measured(self, start, finish):
        transport = MagicMock()
        transport.stdout = io.StringIO('{"id":1,"result":{}}\n' +
                                      json.dumps({"id": 2, "result": self.data}) + "\n")
        with patch("capacity.subprocess.Popen") as proc, patch("capacity.time.time") as now:
            proc.return_value.__enter__.return_value = transport
            # The second measurement follows the reply, never precedes it.
            now.side_effect = lambda: finish if transport.stdout.tell() == len(
                transport.stdout.getvalue()) else start
            return capacity("fake")

    def test_slow_reply_does_not_buy_more_reserve(self):
        self.window.update(windowDurationMins=300, usedPercent=1, resetsAt=18780)
        self.assertEqual(assess(self.data, 1010)["status"], "estimate")
        result = self.measured(1000, 1010)
        self.assertEqual(result["status"], "hold")
        self.assertEqual(result["windows"][0]["projectedRemainingPercent"], 18)
        self.assertEqual(self.measured(1010, 1010)["status"], "estimate")

    def test_clock_reversal_or_reset_during_read_precludes_estimate(self):
        for start, end in ((3500, 3499), (5399, 5400), (5399, 5401), (1799, 1810)):
            with self.subTest(start=start, end=end):
                self.assertEqual(self.measured(start, end)["status"], "unknown")
        self.data["rateLimits"]["secondary"] = {**self.window, "resetsAt": 3502}
        self.assertEqual(self.measured(3500, 3504)["status"], "unknown")
        self.data["ordinaryUsageAllowed"] = False
        self.assertEqual(self.measured(3500, 3504)["status"], "hold")

    def test_all_windows_and_native_blocks_apply(self):
        self.data["rateLimits"]["secondary"] = {**self.window, "usedPercent": 93}
        for payload in (self.data, {**self.data, "ordinaryUsageAllowed": False},
                        {"ordinaryUsageAllowed": True, "rateLimits": {"spendControlReached": True}}):
            self.assertEqual(assess(payload, 3600)["status"], "hold")

    def test_other_limits_cannot_be_hidden_by_a_healthy_default(self):
        for bucket in ({"spendControlReached": True},
                       {"rateLimitReachedType": "workspace_member_usage_limit_reached"},
                       {"primary": {**self.window, "usedPercent": 40}},
                       {"primary": self.window, "secondary": {**self.window, "usedPercent": 58}}):
            with self.subTest(bucket=bucket):
                self.data["rateLimitsByLimitId"] = {"additional": bucket}
                self.assertEqual(assess(self.data, 3600)["status"], "hold")

    def test_mirrored_windows_are_not_counted_twice_or_named(self):
        default = {**self.data["rateLimits"], "limitId": "private-default"}
        extra = {"primary": {**self.window, "usedPercent": 35}, "limitName": "private-extra"}
        self.data["rateLimitsByLimitId"] = {"private-default": default, "private-extra": extra}
        result = assess(self.data, 3600)
        self.assertEqual(result["status"], "estimate")
        self.assertEqual(sorted(w["projectedRemainingPercent"] for w in result["windows"]), [30, 74])
        self.assertNotIn("private", json.dumps(result))

    def test_partial_quota_map_is_not_a_positive_estimate(self):
        for other in ([], {"extra": None}, {"extra": {}},
                      {"extra": {"primary": {**self.window, "resetsAt": 3599}}}):
            with self.subTest(other=other):
                self.data["rateLimitsByLimitId"] = other
                self.assertEqual(assess(self.data, 3600), assess(None, 3600))
        for other in (None, {}):
            self.data["rateLimitsByLimitId"] = other
            self.assertEqual(assess(self.data, 3600)["status"], "estimate")

    def test_explicit_block_outweighs_missing_other_data(self):
        for data in ({"ordinaryUsageAllowed": False},
                     {"rateLimitsByLimitId": {"extra": {"spendControlReached": True}}},
                     {**self.data, "rateLimitsByLimitId": {"unknown": {}, "stop": {
                         "primary": {**self.window, "usedPercent": 60}}}}):
            self.assertEqual(assess(data, 3600)["status"], "hold")

    def test_undated_spending_period_has_no_invented_forecast(self):
        for pct, expected in ((20, "hold"), (15, "hold"), (65, "unknown"),
                              (None, "unknown"), (True, "unknown"), (140, "unknown")):
            with self.subTest(remaining=pct):
                self.data["rateLimits"]["individualLimit"] = {
                    "remainingPercent": pct, "resetsAt": 5400, "limit": "private", "used": "private"}
                result = assess(self.data, 3600)
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["windows"], [])
                self.assertNotIn("private", json.dumps(result))

    def test_incomplete_expired_or_invalid_never_approves(self):
        for data in [None, {}, {"rateLimits": {}}, {"ordinaryUsageAllowed": True,
                        "rateLimits": {"primary": self.window, "secondary": {}}}]:
            self.assertEqual(assess(data, 3600)["status"], "unknown")
        for now in (1799, 1800, 5400, 5401):
            self.assertEqual(assess(self.data, now)["status"], "unknown")
        for value in [True, None, "2", 101, -2]:
            self.window["usedPercent"] = value
            self.assertEqual(assess(self.data, 3600)["status"], "unknown")

    def test_reader_neither_starts_a_chat_nor_exposes_identity(self):
        from types import SimpleNamespace
        raw = {**self.data, "accountId": "secret", "credits": {"balance": "secret"}}
        output = io.StringIO('{"id":1,"result":{}}\n{"method":"note"}\n' +
                             json.dumps({"id": 2, "result": raw}) + "\n")
        transport = SimpleNamespace(stdin=io.StringIO(), stdout=output)
        with patch("capacity.time.time", return_value=3600):
            result = assess(*_read(transport))
        self.assertEqual([json.loads(s)["method"] for s in transport.stdin.getvalue().splitlines()],
                         ["initialize", "initialized", "account/rateLimits/read"])
        self.assertNotIn("secret", json.dumps(result))

    def test_no_local_cli_no_access_no_fallback(self):
        with tempfile.TemporaryDirectory() as home:
            proc = subprocess.run(
                [sys.executable, "-IB", str(MODULE / "lib" / "capacity.py")],
                cwd=home, env={"PATH": home, "HOME": home}, check=False,
                text=True, capture_output=True, timeout=5)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stdout), {**assess(None, 0), "reason": "client_unavailable"})
            self.assertEqual(proc.stderr, "")
            self.assertEqual(list(Path(home).iterdir()), [])

    def test_unavailable_limit_is_distinct_from_a_client_that_cannot_start(self):
        with tempfile.TemporaryDirectory() as home:
            cli = Path(home) / "codex"
            for reason, reply in [
                ("client_unavailable", None),
                ("quota_unavailable", {"error": {"code": -32603, "message": "private"}}),
                ("incomplete", {"result": {"rateLimits": {}, "accountId": "private"}}),
                ("invalid_reply", {"unexpected": "private"}),
            ]:
                with self.subTest(reason=reason):
                    cli.write_text(f"#!{sys.executable} -I\n" + """
import json, sys
print("private", file=sys.stderr)
reply = """ + repr(reply) + """
if reply is None:
    sys.exit(1)
assert json.loads(input())["method"] == "initialize"
print(json.dumps({"id":1,"result":{}}), flush=True)
assert json.loads(input())["method"] == "initialized"
assert json.loads(input())["method"] == "account/rateLimits/read"
print(json.dumps({"id":2, **reply}), flush=True)
assert not sys.stdin.read()
""")
                    cli.chmod(0o700)
                    proc = subprocess.run(
                        [sys.executable, "-IB", str(MODULE / "lib" / "capacity.py")],
                        cwd=home, env={"PATH": home, "HOME": home},
                        text=True, capture_output=True, timeout=6)
                    self.assertEqual(proc.returncode, 2)
                    self.assertEqual(json.loads(proc.stdout),
                                     {**assess(None, 0), "reason": reason})
                    self.assertEqual(proc.stderr, "")
    def test_cli_prints_only_window_summary_and_rejects_unexpected_options(self):
        with tempfile.TemporaryDirectory() as home:
            cli = Path(home) / "codex"
            cli.write_text(f"#!{sys.executable} -I\n" + """
import json, sys, time
assert sys.argv[1:] == ['app-server', '--stdio']
def request():
    return json.loads(input())
one = request()
assert one['method'] == 'initialize'
print(json.dumps({'id': one['id'], 'result': {}}), flush=True)
assert request()['method'] == 'initialized'
two = request()
assert two['method'] == 'account/rateLimits/read'
window = dict(windowDurationMins=60, usedPercent=1, resetsAt=int(time.time())+1800)
answer = dict(ordinaryUsageAllowed=True, rateLimits={'primary':window}, accountId='private')
print(json.dumps({'id': two['id'], 'result': answer}), flush=True)
assert not sys.stdin.read()
""")
            cli.chmod(0o700)
            def run(*args):
                return subprocess.run(
                    [sys.executable, "-IB", str(MODULE / "lib" / "capacity.py"), *args],
                    cwd=home, env={"PATH": home, "HOME": home},
                    text=True, capture_output=True, timeout=6)
            proc = run()
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(json.loads(proc.stdout)["status"], "estimate")
            self.assertNotIn("private", proc.stdout + proc.stderr)
            self.assertNotEqual(run("--host", "example.invalid").returncode, 0)
            self.assertEqual([cli], list(Path(home).iterdir()))
