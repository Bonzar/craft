"""An operator may still have a compose window open when a colleague leaves."""

from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_delivery import CFG, KEY, NEW_REV, REV, delivery, pack, uid
from release import contact_hash, deploy, remote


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

    def package(self, cfg):
        directory = self.home / "directory.json"
        directory.write_text(json.dumps(cfg))
        with patch("release.__file__", str(self.home / "release.py")):
            return pack(directory)

    def active(self):
        return subprocess.check_output([sys.executable, "-IB", str(self.release), "current"],
                                       env=self.env, text=True, timeout=5).strip()

    def install(self, cfg, *, previous=None, succeeds=True, contacts=False):
        payload = self.package(cfg)
        base = self.active() if previous is None else previous
        cmd = [sys.executable, "-IB", str(self.release), "install",
               hashlib.sha256(payload).hexdigest(), base]
        if contacts:
            cmd.extend(["--contacts", contact_hash(cfg)])
        result = subprocess.run(cmd, input=payload, capture_output=True, env=self.env, timeout=5)
        self.assertEqual(result.returncode == 0, succeeds, result.stderr)
        return result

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

    def test_only_a_live_question_can_reach_a_consultation_address(self):
        restricted = {**self.updated, "consult": {KEY[0]: uid(6)}}
        self.install(restricted, contacts=True)
        self.assertNotEqual(self.status().returncode, 0)
        route = (*KEY, "--consult", "--sender", uid(6))
        with self.composing(route, command="send", expected="unavailable"):
            self.install(self.updated, contacts=True)
        self.assertFalse(self.started.exists())
        self.install(restricted, contacts=True)
        with self.composing(route, command="send", expected="deliver"):
            pass
        self.assertTrue(self.started.exists())
        result = subprocess.run([sys.executable, "-IB", str(self.client), "status"],
                                input=" ".join((*route, "--outcome")), capture_output=True,
                                text=True, env=self.env, timeout=5, check=True)
        self.assertEqual(result.stdout.strip(), "accepted")
        self.install(CFG, contacts=True)
        self.assertEqual(self.status().stdout.strip(), "ready")

    def test_chat_retired_while_composing(self):
        with self.composing():
            self.install(self.updated, contacts=True)
            self.assertNotEqual(self.status().returncode, 0)
            self.former.unlink()
        self.assertFalse(self.started.exists())
        self.install(CFG, contacts=True)
        self.assertEqual(self.status().stdout.strip(), "ready")

    def test_stale_signup_cannot_restore_a_departed_chat(self):
        earlier = self.active()
        joining = {**CFG, "channels": [*CFG["channels"], uid(93)]}
        self.install(self.updated, contacts=True)
        active = self.client.resolve()
        contents = set(active.parent.iterdir())
        for baseline in (earlier, "none", "", "not-a-release"):
            with self.subTest(baseline=baseline):
                self.install(joining, previous=baseline, succeeds=False, contacts=True)
                self.assertEqual(self.client.resolve(), active)
                self.assertEqual(set(active.parent.iterdir()), contents)
                self.assertNotEqual(self.status().returncode, 0)
        self.install({**self.updated, "channels": [*self.updated["channels"], uid(93)]},
                     contacts=True)
        self.assertNotEqual(self.status().returncode, 0)

    def test_corrupted_or_missing_active_package_requires_reconciliation(self):
        previous = self.active()
        self.former.write_bytes(b"not the confirmed client")
        self.install(self.updated, previous=previous, succeeds=False)
        self.former.unlink()
        self.install(self.updated, previous=previous, succeeds=False)
        self.install(self.updated, previous="none", succeeds=False)
        self.assertTrue(self.client.is_symlink())
        self.assertEqual(self.client.resolve(), self.former)

    def test_code_rollback_cannot_reinstall_yesterdays_directory(self):
        # The active digest is correct and the size is unchanged. A full
        # rollback would revive a retired chat and silently drop its successor.
        changed = {**self.updated, "channels": [*self.updated["channels"], uid(93)]}
        self.install(changed, contacts=True)
        current = self.active()
        with (self.home / "delivery.py").open("a") as code:
            code.write("\n# previous release\n")
        payload = self.package(CFG)
        digest = hashlib.sha256(payload).hexdigest()
        result = subprocess.run([sys.executable, "-IB", str(self.release), "install",
                                 digest, current], input=payload, capture_output=True,
                                env=self.env, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.active(), current)
        self.assertNotEqual(self.status().returncode, 0)
        self.install(changed)
        self.assertNotEqual(self.active(), current)
        self.assertNotEqual(self.status().returncode, 0)

    def test_busy_window_skips_install_instead_of_switching_after_release(self):
        fd = os.open(self.former.parent, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        base = self.active()
        marker = os.readlink(self.client)
        before = set(self.former.parent.iterdir())
        for lock in (fcntl.LOCK_SH, fcntl.LOCK_EX):
            for cfg, contacts in ((CFG, False), (self.updated, True)):
                with self.subTest(lock=lock, contacts=contacts):
                    fcntl.flock(fd, lock | fcntl.LOCK_NB)
                    try:
                        stopped = self.install(cfg, previous=base, contacts=contacts, succeeds=False)
                    finally:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    self.assertIn(b'busy', stopped.stderr)
                    self.assertNotIn(b'Traceback', stopped.stderr)
                    self.assertEqual(self.active(), base)
                    self.assertEqual(os.readlink(self.client), marker)
                    self.assertEqual(set(self.former.parent.iterdir()), before)
        self.assertFalse(self.started.exists())
        self.install(self.updated, contacts=True)
        self.assertNotEqual(self.active(), base)

    def test_parallel_installers_declaring_the_same_base_cannot_both_win(self):
        previous = self.active()
        rosters = [self.updated, {**CFG, "guide": uid(93)}]
        payloads = [self.package(r) for r in rosters]
        commands = [[sys.executable, "-IB", str(self.release), "install",
                     hashlib.sha256(data).hexdigest(), previous, "--contacts", contact_hash(r)]
                    for data, r in zip(payloads, rosters)]
        with ExitStack() as stack:
            attempts = []
            for cmd, data in zip(commands, payloads):
                stream = stack.enter_context(tempfile.TemporaryFile())
                stream.write(data)
                stream.seek(0)
                attempts.append(stack.enter_context(subprocess.Popen(
                    cmd, env=self.env, stdin=stream, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE)))
            for p in attempts:
                p.communicate(timeout=8)
            self.assertEqual(sorted(p.returncode for p in attempts), [0, 1])
            winner = next(i for i, p in enumerate(attempts) if p.returncode == 0)
            self.assertEqual(self.client.read_bytes(), payloads[winner])
            self.assertEqual(len(list(self.former.parent.glob("*.pyz"))), 2)

    def delayed_change(self, start, change, *, contacts=True, rollback=False):
        # The operator already read the directory and sent the command.
        # The upload finishes only after the exact same bytes return.
        original = self.client.read_bytes()
        script = self.home / "delivery.py"
        code = script.read_bytes()
        if rollback:
            script.write_bytes(code + b"\n# rollback version\n")
        payload = self.package(change)
        cmd = [sys.executable, "-IB", str(self.release), "install",
               hashlib.sha256(payload).hexdigest(), self.active()]
        if contacts:
            cmd.extend(["--contacts", contact_hash(change)])
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=self.env) as delayed:
            try:
                delayed.stdin.write(payload[:1])
                delayed.stdin.flush()
                self.install(change, contacts=contacts)
                script.write_bytes(code)
                self.install(start, contacts=contacts)
                latest = self.active()
                self.assertEqual(self.client.read_bytes(), original)
                _, err = delayed.communicate(payload[1:], timeout=6)
                self.assertNotEqual(delayed.returncode, 0, err)
                self.assertIn(b"active release changed", err)
                self.assertEqual(self.active(), latest)
                self.assertEqual(self.client.read_bytes(), original)
            finally:
                if delayed.poll() is None:
                    delayed.kill()
        # A newly reviewed operation must still be possible.
        fresh = self.active()
        self.install(start)
        self.assertNotEqual(self.active(), fresh)
        self.assertEqual(self.client.read_bytes(), original)
        self.assertEqual(len(list(self.former.parent.glob(".active-*"))), 1)

    def test_delayed_departure_cannot_remove_a_readmitted_chat(self):
        self.delayed_change(CFG, self.updated)
        self.assertEqual(self.status().stdout.strip(), "ready")

    def test_delayed_signup_cannot_revive_a_chat_after_its_departure(self):
        self.install(self.updated, contacts=True)
        self.delayed_change(self.updated, CFG)
        self.assertNotEqual(self.status().returncode, 0)

    def test_identical_reinstallation_invalidates_a_pending_command(self):
        self.delayed_change(CFG, CFG, contacts=False)

    def test_delayed_code_rollback_cannot_override_newer_decision(self):
        self.delayed_change(CFG, CFG, contacts=False, rollback=True)

    def test_legacy_activation_only_pins_the_existing_package(self):
        # Model the old direct link in this disposable installation.
        old = Path(os.readlink(self.client))
        self.client.unlink()
        self.client.symlink_to(self.former)
        old.unlink()
        first = self.active()
        self.assertEqual(first, self.former.stem + ".legacy")
        self.install(self.updated, contacts=True, succeeds=False)
        self.install(CFG, previous=self.former.stem, succeeds=False)
        self.assertEqual(self.active(), first)
        self.install(CFG)
        baseline = self.active()
        self.assertRegex(baseline, r"^[0-9a-f]{64}\.[0-9a-f]{32}$")
        self.assertEqual(self.client.resolve(), self.former)
        self.install(CFG, previous=first, succeeds=False)
        self.install(self.updated, contacts=True)
        self.assertNotEqual(self.active(), baseline)
        self.assertNotEqual(self.status().returncode, 0)

    def test_inspect_returns_only_the_activation_without_updating_it(self):
        earlier = self.active()
        with patch("release.subprocess.run") as ssh:
            remote("config path", "current")
            self.assertEqual(ssh.call_args.kwargs, dict(input=b"", check=True))
            command = ssh.call_args.args[0]
        self.assertEqual(command[:-1], ["ssh", "-F", "config path", "craft-vm"])
        out = subprocess.check_output(shlex.split(command[-1]), env=self.env,
                                      text=True, timeout=5)
        self.assertEqual(out, earlier + "\n")
        self.assertEqual(self.active(), earlier)

    def test_unknown_activation_does_not_fall_back_to_package_checksum(self):
        expected = self.active()
        digest = self.former.stem
        for bad in (digest, digest + ".legacy", digest + "." + "a" * 32, "none"):
            self.install(self.updated, previous=bad, contacts=True, succeeds=False)
        self.assertEqual(self.active(), expected)
        marker = Path(os.readlink(self.client))
        marker.unlink()
        self.install(self.updated, previous=expected, contacts=True, succeeds=False)
        self.install(CFG, previous="none", succeeds=False)
        self.client.unlink()
        self.install(CFG, previous="none", succeeds=False)
        self.assertFalse(os.path.lexists(self.client))
        self.assertTrue(self.former.exists())

    def test_installer_requires_a_verified_starting_version(self):
        data = self.package(self.updated)
        cmd = [sys.executable, "-IB", str(self.release), "install",
               hashlib.sha256(data).hexdigest()]
        failed = subprocess.run(cmd, input=data, env=self.env, capture_output=True, timeout=5)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(self.client.resolve(), self.former)

    def test_remote_install_command_preserves_the_reviewed_baseline(self):
        with (self.home / "delivery.py").open("a") as code:
            code.write("\n# next client version\n")
        data = self.package(CFG)
        archived = self.home / "next.pyz"
        archived.write_bytes(data)
        digest, previous = hashlib.sha256(data).hexdigest(), self.active()
        config = str(self.home / "no network")
        with patch("release.subprocess.run") as ssh:
            with self.assertRaises(SystemExit):
                deploy(archived, config, digest, "")
            ssh.assert_not_called()
            deploy(archived, config, digest, previous)
            ssh.assert_called_once()
            args = ssh.call_args.args[0]
            self.assertEqual(args[:-1], ["ssh", "-F", config, "craft-vm"])
            self.assertEqual(ssh.call_args.kwargs, {"input": data, "check": True})
        # Run exactly the inline installer on a disposable, local HOME.
        cmd = shlex.split(args[-1])
        self.assertEqual(cmd[:3], ["python3", "-I", "-c"])
        self.assertEqual(cmd[-3:], ["install", digest, previous])
        for expected in (0, 1):
            result = subprocess.run(cmd, input=data, capture_output=True, env=self.env, timeout=6)
            self.assertEqual(result.returncode, expected, result.stderr)
            self.assertEqual(self.active().split(".")[0], digest)

    def test_deploy_rechecks_the_hire_and_sends_no_employee_records(self):
        # Execute the actual inline installer with no network and a fake CLI.
        active = {**CFG, "inbox": uid(26), "intake": uid(5)}
        self.install(active, contacts=True)
        base, old = self.active(), self.client.resolve()
        proposed = {**active, "channels": [*active["channels"], uid(14)]}
        package = self.home / "candidate.pyz"
        payload = self.package(proposed)
        package.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        snapshot = self.home / "confirmation.json"
        approval = dict(
            locations={k: v for k, v in active.items() if k not in ("channels", "intake")},
            intake_head=uid(105), complete=True, joining=uid(114), baseline=base,
            people=[dict(id=uid(i+100), type="collectionItem",
                         properties=dict(state="Работает", availability="Принимает задачи"),
                         content=[dict(markdown="[Написать в рабочий чат]"
                                       f"(https://chatgpt.com/local/{uid(i)})")])
                    for i in range(5, 15)],
            bindings=[dict(employee=uid(i+100), channel=uid(i), admitted=True)
                      for i in range(5, 15)])
        with patch("release.subprocess.run") as ssh:
            def submit(edits, sha=digest):
                snapshot.write_text(json.dumps({**approval, **edits}))
                deploy(package, "none", sha, base, active=old, snapshot=snapshot)
            for edits in ({"joining": uid(105)}, {"complete": False}, {"baseline": None},
                          {"baseline": base.split(".")[0] + ".legacy"},
                          {"bindings": approval["bindings"][1:]}):
                with self.assertRaises(SystemExit):
                    submit(edits)
                ssh.assert_not_called()
            # A different package with a correct checksum must also be refused.
            package.write_bytes(self.package({**proposed, "intake": uid(6)}))
            with self.assertRaises(SystemExit):
                submit({}, hashlib.sha256(package.read_bytes()).hexdigest())
            ssh.assert_not_called()
            package.write_bytes(payload)
            submit({})
            ssh.assert_called_once()
            line = ssh.call_args.args[0][-1]
            self.assertNotIn(uid(114), line)
            self.assertNotIn(uid(14), line)
            self.assertNotIn(str(snapshot), line)
            self.assertEqual(ssh.call_args.kwargs, {"input": payload, "check": True})
        command = shlex.split(line)
        self.assertEqual(command[-2:], ["--contacts", contact_hash(proposed)])
        for bad in (command[:-2], [*command[:-1], contact_hash(active)]):
            attempt = subprocess.run(bad, input=payload, env=self.env,
                                     capture_output=True, timeout=6)
            self.assertNotEqual(attempt.returncode, 0)
            self.assertEqual(self.active(), base)
        installed = subprocess.run(command, input=payload, env=self.env,
                                   capture_output=True, timeout=6)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(self.active().split(".")[0], digest)

    def test_contact_change_cannot_also_switch_client_code(self):
        with (self.home / "delivery.py").open("a") as code:
            code.write("\n# unreviewed change\n")
        self.install(self.updated, succeeds=False, contacts=True)
        self.assertEqual(self.client.resolve(), self.former)
        self.assertEqual(self.status().stdout.strip(), "ready")

    def test_a_current_contact_still_gets_the_message(self):
        with self.composing():
            pass
        self.assertTrue(self.started.exists())
        self.assertEqual(self.status().stdout.strip(), "recorded")

    def rollback_while_waiting(self, command):
        with self.composing(command=command, expected="unavailable"):
            self.install(self.updated, contacts=True)
            self.install(CFG, contacts=True)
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
        self.install(self.updated, contacts=True)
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
            self.install(self.updated, contacts=True)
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
