"""An operator may still have a compose window open when a colleague leaves."""

from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_delivery import CFG, KEY, NEW_REV, REV, delivery, pack


class RetiringContact(unittest.TestCase):
    def setUp(self):
        from test_delivery import CLI_ACCEPTS

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.env = {**os.environ, "HOME": folder.name}
        self.client = self.home / ".local/bin/company-handover"
        self.release = Path(delivery.__file__).with_name("release.py")
        self.started = self.home / "launched"
        fake = self.home / "test-cli"
        fake.write_text(f"#!{sys.executable} -I\nimport sys\nsys.stdin.read()\n"
                        f"open({str(self.started)!r}, 'x').close()\n" + CLI_ACCEPTS)
        fake.chmod(0o700)
        code = Path(delivery.__file__).read_text()
        local = code.replace('CODEX = "/usr/local/bin/codex"', f"CODEX = {str(fake)!r}")
        self.assertNotEqual(code, local)
        (self.home / "delivery.py").write_text(local)
        self.install(CFG)
        self.former = self.client.resolve()
        self.updated = {**CFG, "channels": CFG["channels"][1:]}

    def install(self, cfg):
        directory = self.home / "directory.json"
        directory.write_text(json.dumps(cfg))
        with patch("release.__file__", str(self.home / "release.py")):
            payload = pack(directory)
        subprocess.run([sys.executable, "-IB", str(self.release), "install",
                        hashlib.sha256(payload).hexdigest()], input=payload,
                       capture_output=True, env=self.env, check=True, timeout=5)

    @contextmanager
    def composing(self, route=KEY, *, client=None, command="write", expected=None):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        with subprocess.Popen([sys.executable, "-IB", str(client or self.client), command],
                              stdin=slave, stdout=slave, stderr=slave,
                              start_new_session=True, env=self.env) as proc:
            try:
                def expect(prompt):
                    screen = b""
                    while prompt.encode() not in screen:
                        self.assertTrue(select.select([master], [], [], 4)[0])
                        screen += os.read(master, 1024)
                        self.assertLess(len(screen), 4096)
                expect("Адреса и параметры")
                if command == "write":
                    os.write(master, (" ".join(route) + "\n").encode())
                    expect("Сообщение коллеге")
                yield
                line = "Что изменилось в расчёте?" if command == "write" else " ".join(route)
                os.write(master, (line + "\n").encode())
                if expected:
                    expect(expected)
                self.assertEqual(proc.wait(5), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()

    def status(self):
        return subprocess.run([sys.executable, "-IB", str(self.client), "status"],
                              input=" ".join(KEY), capture_output=True, text=True,
                              env=self.env, timeout=5)

    def test_chat_retired_while_composing(self):
        with self.composing():
            self.install(self.updated)
            self.assertNotEqual(self.status().returncode, 0)
            self.former.unlink()
        self.assertFalse(self.started.exists())
        self.install(CFG)
        self.assertEqual(self.status().stdout.strip(), "ready")

    def test_a_current_contact_still_gets_the_message(self):
        with self.composing():
            pass
        self.assertTrue(self.started.exists())
        self.assertEqual(self.status().stdout.strip(), "recorded")

    def rollback_while_waiting(self, command):
        with self.composing(command=command, expected="unavailable"):
            self.install(self.updated)
            self.install(CFG)
            self.assertEqual(self.client.resolve(), self.former)
        self.assertFalse(self.started.exists())
        self.assertEqual(self.status().stdout.strip(), "ready")
        with self.composing(command=command, expected="deliver"):
            pass
        self.assertTrue(self.started.exists())
        self.assertEqual(self.status().stdout.strip(), "recorded")

    def test_rollback_cannot_revive_a_direct_draft(self):
        self.rollback_while_waiting("write")

    def test_rollback_cannot_revive_a_reserve_prompt(self):
        self.rollback_while_waiting("send")

    def test_reinstalling_the_same_package_also_retires_the_draft(self):
        with self.composing(expected="unavailable"):
            self.install(CFG)
        self.assertFalse(self.started.exists())
        self.assertEqual(self.status().stdout.strip(), "ready")

    def test_retained_rollback_copy_cannot_launch_a_turn(self):
        self.install(self.updated)
        with self.composing(client=self.former):
            pass
        self.assertFalse(self.started.exists())
        with self.composing((self.updated["channels"][0], *KEY[1:])):
            pass
        self.assertTrue(self.started.exists())

    def test_independent_senders_can_share_the_launch_window(self):
        fd = os.open(self.former.parent, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        with patch.object(Path, "home", return_value=self.home):
            with ExitStack() as first, ExitStack() as second:
                self.assertTrue(delivery.current_release(first, self.former,
                                                         delivery.pin_activation(first)))
                self.assertTrue(delivery.current_release(second, self.former,
                                                         delivery.pin_activation(second)))
                first.close()
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_retired_draft_cannot_erase_the_new_owners_reminder(self):
        from test_delivery import capture

        state = self.home / ".local/state/company-handover"
        former, card, _ = KEY
        worker, owner = self.updated["channels"][:2]
        calls = []
        with self.composing([former, card, card, "--owner", owner, "--revision", REV]):
            self.install(self.updated)
            result = delivery.action(self.updated, state, "send", (worker, card, card),
                                     1000, interactive=True, owner=owner, revision=NEW_REV,
                                     execute=capture(calls, 0))
            self.assertEqual(result, "deliver")
        self.assertFalse(self.started.exists())
        self.assertEqual(calls, [worker])
        ready = delivery.action(self.updated, state, "status", (owner, card, card), 1600,
                                interactive=True, pending_for=worker, revision=NEW_REV,
                                execute=self.fail)
        self.assertEqual(ready, "ready")
