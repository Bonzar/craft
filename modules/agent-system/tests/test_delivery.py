import json
import hashlib
import multiprocessing as mp
import os
import select
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import UUID
import zipfile
import io

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib" / "channel"))
import delivery
from delivery import action, validate
from release import contact_hash, pack
from roster import directory, reviewed


def uid(n):
    return str(UUID(int=n))


CFG = dict(space=uid(1), guide=uid(3), board=uid(4), contacts=uid(19),
           channels=[uid(i) for i in range(5, 14)])
KEY = uid(5), uid(20), uid(21)
REV = "2025-09-10T07:32:00.000+03:00"
NEW_REV = "2025-09-10T07:52:00.000+03:00"


CLI_ACCEPTS = """
print('{"type":"thread.started","thread_id":"' + sys.argv[-2] + '"}')
print('{"type":"turn.started"}', flush=True)
"""


def accepted(*_):
    return "accepted"


def capture(calls, field=None):
    def receive(target, body):
        pair = target, body
        calls.append(pair if field is None else pair[field])
        return "accepted"
    return receive


def run(path, op, key=KEY, now=1000, execute=accepted):
    return action(CFG, Path(path), op, key, now, interactive=True, execute=execute)


def send_while_paused(path, started, release):
    def hold(*_):
        started.set()
        if not release.wait(15):
            raise TimeoutError("test peer did not finish")
        return "accepted"
    run(path, "send", execute=hold)


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.cards = [dict(id=uid(k), type="collectionItem", title="Коллега",
                           properties=dict(role="Инженер", state="Работает",
                                           availability="Принимает задачи"),
                           content=[{"markdown": f"[Написать в рабочий чат](https://chatgpt.com/local/{uid(k+50)})"}])
                      for k in (30, 31, 32)]
        self.grants = [dict(employee=uid(k), channel=uid(k+50), admitted=True) for k in (30, 31)]
        self.locations = {k: v for k, v in CFG.items() if k != "channels"}
        self.locations["inbox"] = uid(60)

    def build(self, head=30, complete=True):
        return directory(self.locations, self.cards, self.grants, uid(head), complete=complete)

    def test_isolated_directory_and_pack_after_a_departure(self):
        channel = Path(delivery.__file__).parent
        # Same invocation as in the operator guide, without this test's sys.path.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "delivery.py").write_text("raise RuntimeError('wrong module')\n")
            self.cards[1]["properties"]["state"] = "Завершил работу"
            self.grants.append(dict(employee=uid(32), channel=uid(82), admitted=True))
            snapshot = dict(locations=self.locations, people=self.cards, bindings=self.grants,
                            intake_head=uid(30), complete=True)
            roster = subprocess.run(
                [sys.executable, "-IB", str(channel / "roster.py")],
                cwd=root, input=json.dumps(snapshot), capture_output=True, text=True, timeout=5)
            self.assertEqual(roster.returncode, 0, roster.stderr)
            self.assertEqual(json.loads(roster.stdout)["channels"], [uid(80), uid(82)])

            directory = root / "directory.json"
            directory.write_text(roster.stdout)
            package = root / "client.pyz"
            built = subprocess.run(
                [sys.executable, "-IB", str(channel / "release.py"), "pack",
                 str(directory), str(package)], cwd=root, capture_output=True, text=True, timeout=5)
            self.assertEqual(built.returncode, 0, built.stderr)
            self.assertEqual(built.stdout.strip(), hashlib.sha256(package.read_bytes()).hexdigest())
            with zipfile.ZipFile(package) as client:
                self.assertEqual(json.loads(client.read("directory.json")), self.build())

    def test_one_directory_multiple_people_with_the_same_name_and_job(self):
        config = self.build()
        self.assertEqual(config["channels"], [uid(80), uid(81)])
        self.assertEqual(config["intake"], uid(80))
        self.assertEqual(self.build(31)["intake"], uid(81))
        self.cards[1]["properties"]["role"] = "Новая должность"
        self.cards.reverse()
        self.assertEqual(config, self.build())
        self.assertNotIn("role", json.dumps(config))
        self.assertNotIn(uid(32), json.dumps(config))

    def test_one_hire_keeps_all_existing_contacts_and_desks(self):
        from roster import onboard
        candidate = dict(locations=self.locations, people=self.cards,
                         bindings=[*self.grants, dict(employee=uid(32), channel=uid(82), admitted=True)],
                         complete=True, intake_head=uid(30))
        active = self.build()
        expected = {**active, "channels": [uid(80), uid(81), uid(82)]}
        self.assertEqual(onboard(active, uid(32), candidate), expected)
        self.assertEqual(active, self.build())
        # A retry can never open or attach another chat.
        with self.assertRaises(ValueError):
            onboard(expected, uid(32), candidate)
        for edit in ({"bindings": candidate["bindings"][1:]},
                     {"bindings": candidate["bindings"][::2]},
                     {"bindings": self.grants}, {"complete": False},
                     {"intake_head": uid(31)}, {"hr_contact": uid(31)},
                     {"locations": {**self.locations, "board": uid(44)}}):
            with self.subTest(edit=list(edit)), self.assertRaises(ValueError):
                onboard(active, uid(32), {**candidate, **edit})
        with self.assertRaises(ValueError):
            onboard(active, uid(30), candidate)
        for field, value in (("state", None), ("state", "Завершил работу"),
                             ("availability", "По согласованию")):
            with self.subTest(field=field, value=value), patch.dict(
                    self.cards[2]["properties"], {field: value}), self.assertRaises(ValueError):
                onboard(active, uid(32), candidate)

    def test_full_cli_requires_a_grant_for_every_direct_recipient(self):
        # Pagination being complete says nothing about an omitted admission.
        source = Path(delivery.__file__).with_name("roster.py")
        snapshot = dict(locations=self.locations, people=self.cards, bindings=self.grants,
                        complete=True, intake_head=uid(30))
        def attempt():
            return subprocess.run([sys.executable, "-IB", str(source)],
                                  input=json.dumps(snapshot), text=True,
                                  capture_output=True, timeout=5)
        missing = attempt()
        self.assertNotEqual(missing.returncode, 0)
        self.assertNotIn(uid(32), missing.stderr)
        self.assertEqual(missing.stdout, "")
        self.cards[2]["properties"]["availability"] = "По согласованию"
        ok = attempt()
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout), self.build())

    def test_single_admission_cli_verifies_the_supplied_active_package(self):
        channel = Path(delivery.__file__).parent
        payload = dict(locations=self.locations, people=self.cards, complete=True,
                       intake_head=uid(30), joining=uid(32),
                       bindings=[*self.grants, dict(employee=uid(32), channel=uid(82), admitted=True)])
        with tempfile.TemporaryDirectory() as tmp:
            baseline = Path(tmp) / "base.json"
            baseline.write_text(json.dumps(self.build()))
            package = Path(tmp) / "active.pyz"
            package.write_bytes(pack(baseline))
            sha = hashlib.sha256(package.read_bytes()).hexdigest()

            def attempt(pinned, changes):
                return subprocess.run(
                    [sys.executable, "-IB", str(channel / "roster.py"), "--join", str(package), pinned],
                    cwd=tmp, input=json.dumps({**payload, **changes}), capture_output=True,
                    text=True, timeout=5)

            token = sha + "." + "c" * 32
            payload["baseline"] = token
            result = attempt(token, {})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout),
                             {**self.build(), "channels": [uid(80), uid(81), uid(82)]})
            wrong = "a" * 64 + "." + "c" * 32
            for digest, edit in ((wrong, {"baseline": wrong}), (sha, {"baseline": sha}),
                                 (token, {"baseline": sha + ".legacy"}),
                                 (token, {"joining": uid(31)}),
                                 (token, {"bindings": payload["bindings"][::2]})):
                failure = attempt(digest, edit)
                self.assertNotEqual(failure.returncode, 0)
                self.assertEqual(failure.stdout, "")
                self.assertNotIn(uid(32), failure.stderr)

    def test_explicit_departure_or_replacement_preserves_unrelated_contacts(self):
        active = self.build()
        self.cards[1]["properties"]["state"] = "Завершил работу"
        self.cards[2]["properties"]["availability"] = "По согласованию"
        snapshot = dict(locations=self.locations, people=self.cards, bindings=self.grants[:1],
                        complete=True, intake_head=uid(30))
        change = {"remove": [uid(81)]}
        for edit in ({}, {"change": {}}, {"change": {"remove": [uid(80)]}},
                     {"change": change, "joining": None}, {"change": {"remove": [uid(81)] * 2}},
                     {"change": {"set": {"channels": [uid(80)]}}}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                reviewed({**snapshot, **edit}, active)
        self.assertEqual(reviewed({**snapshot, "change": change}, active)["channels"], [uid(80)])
        # A replacement changes the set but not the number of addresses.
        self.cards[2]["properties"]["availability"] = "Принимает задачи"
        snapshot["bindings"].append(dict(employee=uid(32), channel=uid(82), admitted=True))
        with self.assertRaises(ValueError):
            reviewed({**snapshot, "change": change}, active)
        change["add"] = [uid(82)]
        self.assertEqual(reviewed({**snapshot, "change": change}, active)["channels"],
                         [uid(80), uid(82)])
        snapshot["intake_head"] = uid(32)
        with self.assertRaises(ValueError):
            reviewed({**snapshot, "change": change}, active)
        change["set"] = {"intake": uid(82)}
        self.assertEqual(reviewed({**snapshot, "change": change}, active)["intake"], uid(82))

    def test_cannot_disguise_a_hire_as_a_change_of_intake(self):
        active = self.build()
        self.grants.append(dict(employee=uid(32), channel=uid(82), admitted=True))
        source = dict(locations=self.locations, people=self.cards, bindings=self.grants,
                      complete=True, intake_head=uid(32))
        change = {"add": [uid(82)], "set": {"intake": uid(82)}}
        for edit in ({"change": change}, {"joining": uid(32)},
                     {"change": None, "joining": uid(32)}):
            with self.assertRaises(ValueError):
                reviewed({**source, **edit}, active)

    def test_craft_employee_ids_keep_their_case_without_expanding_chat_access(self):
        employee = uid(30).upper()
        self.cards[0]["id"] = employee
        with self.assertRaises(ValueError):
            self.build()
        self.grants[0]["employee"] = employee
        cfg = directory(self.locations, self.cards, self.grants, employee, complete=True)
        self.assertEqual(cfg["intake"], uid(80))
        self.assertEqual(cfg["channels"], [uid(80), uid(81)])

    def test_paused_or_unapproved_accounts_never_become_destinations(self):
        for field, value in [("state", "В отпуске"), ("state", "Завершил работу"),
                             ("availability", "По согласованию"), ("state", None)]:
            props = self.cards[1]["properties"]
            old, props[field] = props[field], value
            self.assertEqual(self.build()["channels"], [uid(80)])
            with self.assertRaises(ValueError):
                self.build(31)
            props[field] = old
        self.grants[1]["admitted"] = False
        with self.assertRaises(ValueError):
            self.build()

    def test_copied_record_incomplete_read_and_swapped_channels(self):
        with self.assertRaises(ValueError):
            self.build(complete=False)
        self.cards.append({**self.cards[1], "id": uid(34)})
        with self.assertRaises(ValueError):
            self.build()
        self.cards.pop()
        self.cards[0]["content"], self.cards[1]["content"] = self.cards[1]["content"], self.cards[0]["content"]
        with self.assertRaises(ValueError):
            self.build()

    def test_missing_or_deceptive_address_is_not_a_provisioned_chat(self):
        card = self.cards[0]
        for link in ([], [dict(markdown="https://chatgpt.com/local/" + uid(80))],
                     [dict(markdown="[Написать в рабочий чат](https://chatgpt.com.example/local/" + uid(80) + ")")]):
            card["content"] = link
            with self.assertRaises(ValueError):
                self.build()


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name)

    def test_racing_real_processes(self):
        attempts = [(self.path, "send")] * 40
        with mp.get_context("spawn").Pool(8) as pool:
            offered = pool.starmap(run, attempts)
            # Peers can arrive while the one launch is still being admitted.
            self.assertEqual(offered.count("deliver"), 1, offered)
            self.assertLessEqual(set(offered), {"deliver", "busy", "recorded"})
            # After admission even a peer that saw busy must find the receipt.
            self.assertEqual(pool.starmap(run, attempts), ["recorded"] * len(attempts))

    def test_other_work_waits_for_one_chat_not_the_whole_company(self):
        context = mp.get_context("spawn")
        started, release = context.Event(), context.Event()
        first = context.Process(target=send_while_paused, args=(self.path, started, release))
        first.start()
        second = KEY[0], uid(71), uid(72)
        independent = uid(6), *second[1:]
        try:
            self.assertTrue(started.wait(8))
            self.assertEqual(run(self.path, "send", execute=self.fail), "busy")
            self.assertEqual(run(self.path, "send", independent), "deliver")
            for op in ("send", "write"):
                state = action(CFG, self.path, op, second, 1001, interactive=True,
                               execute=lambda *_: self.fail("second launch into a busy chat"),
                               read_note=lambda: "Сверь второй материал.")
                self.assertEqual(state, "busy")
                self.assertEqual(run(self.path, "status", second), "ready")
        finally:
            release.set()
            first.join(8)
            if first.is_alive():
                first.kill()
                first.join()
        self.assertEqual(first.exitcode, 0)
        self.assertEqual(run(self.path, "send", execute=self.fail), "recorded")
        self.assertEqual(run(self.path, "send", second), "deliver")
        self.assertEqual(run(self.path, "send", second), "recorded")

    def test_review_returns_once_after_the_owner_finishes_the_original_request(self):
        owner, card, result = KEY
        reviewer, review, revision = uid(6), uid(80), uid(81)
        calls = []

        def notify(key, *, body=None, onward=None):
            def accept(target, text):
                self.assertEqual(target, key[0])
                self.assertIn(card, text)
                self.assertIn(key[2], text)
                self.assertNotRegex(text.casefold(), "квитанц|подтверд[иь]|получил|busy|recorded")
                calls.append((target, key[2]))
                if onward:
                    onward()
                return "accepted"
            return action(CFG, self.path, "write" if body else "send", key, 1000,
                          interactive=True, execute=accept, read_note=lambda: body)

        back = (owner, card, review)

        def return_review():
            # The originator is still in the same conversation.
            self.assertEqual(notify(back, body="В расчёте пропущен срок."), "busy")
            self.assertEqual(run(self.path, "status", back), "ready")

        def ask():
            self.assertEqual(notify((reviewer, card, result), body="Проверь срок.",
                                    onward=return_review), "deliver")

        self.assertEqual(notify(KEY, onward=ask), "deliver")
        self.assertEqual(notify(back), "deliver")
        self.assertEqual(notify(back, body="В расчёте пропущен срок."), "recorded")
        self.assertEqual(notify((reviewer, card, revision)), "deliver")
        self.assertEqual(notify((reviewer, card, revision)), "recorded")
        self.assertEqual(calls, [(owner, result), (reviewer, result),
                                 (owner, review), (reviewer, revision)])

    def test_contention_is_not_an_attempt_and_cannot_start_an_owner_notice(self):
        worker, card, owner = KEY[0], uid(78), uid(6)
        assignment, warning = (worker, card, card), (owner, card, card)
        def launch(*_):
            outcome = action(CFG, self.path, "send", assignment, 1000,
                             interactive=True, execute=lambda *_: self.fail("occupied"),
                             owner=owner, revision=REV)
            self.assertEqual(outcome, "busy")
            self.assertEqual(run(self.path, "status", assignment), "ready")
            state = action(CFG, self.path, "status", warning, 1601, interactive=False,
                           execute=None, pending_for=worker, revision=REV)
            self.assertEqual(state, "unavailable")
            return "accepted"
        self.assertEqual(run(self.path, "send", execute=launch), "deliver")
        self.assertEqual(run(self.path, "send", assignment), "deliver")

    def test_unknown_outcome_releases_chat_and_allows_the_same_request(self):
        def fail(*_):
            raise OSError("lost contact")
        with self.assertRaises(OSError):
            run(self.path, "send", execute=fail)
        self.assertEqual(run(self.path, "status"), "ready")
        self.assertEqual(run(self.path, "send"), "deliver")
        self.assertEqual(run(self.path, "send", execute=self.fail), "recorded")
        self.assertEqual(run(self.path, "send", (KEY[0], KEY[1], uid(76))), "deliver")

    def test_process_exit_frees_the_chat_without_erasing_the_attempt(self):
        context = mp.get_context("spawn")
        started, release = context.Event(), context.Event()
        task = context.Process(target=send_while_paused, args=(self.path, started, release))
        task.start()
        try:
            self.assertTrue(started.wait(8))
        finally:
            task.kill()
            task.join(8)
        self.assertFalse(task.is_alive())
        self.assertEqual(run(self.path, "send"), "deliver")
        self.assertEqual(run(self.path, "send"), "recorded")
        self.assertEqual(run(self.path, "send", (KEY[0], uid(72), uid(73))), "deliver")

    def test_busy_owner_defers_only_the_notice(self):
        owner, worker, card = KEY[0], uid(7), uid(81)
        first = worker, card, card
        self.assertEqual(action(CFG, self.path, "send", first, 1000, interactive=True,
                                execute=accepted, owner=owner, revision=REV), "deliver")

        def notice():
            return action(CFG, self.path, "send", (owner, card, card), 1600,
                          interactive=True, execute=accepted,
                          pending_for=worker, revision=REV)

        def while_busy(*_):
            self.assertEqual(notice(), "busy")
            self.assertEqual(run(self.path, "status", first), "recorded")
            return "accepted"

        self.assertEqual(run(self.path, "send", execute=while_busy), "deliver")
        self.assertEqual(notice(), "deliver")
        self.assertEqual(notice(), "recorded")

    def test_chat_guard_has_no_message_content_and_refuses_symlinks(self):
        self.assertEqual(run(self.path, "send"), "deliver")
        files = list(self.path.glob("posting-*"))
        self.assertEqual(len(files), 1)
        guard = files[0]
        self.assertEqual(guard.stat().st_size, 0)
        self.assertFalse(guard.stat().st_mode & 0o077)
        self.assertNotIn(KEY[0], guard.name)
        other = (KEY[0], uid(88), uid(89))
        guard.unlink()
        guard.symlink_to(self.path / "handover.sqlite")
        with self.assertRaises(OSError):
            run(self.path, "send", other)
        self.assertEqual(run(self.path, "status", other), "ready")

    def test_employee_is_not_required_to_check_in(self):
        with self.assertRaises(ValueError):
            run(self.path, "take")
        self.assertEqual(run(self.path, "status"), "ready")

    def fake_cli(self, script):
        cli = self.path / "codex"
        cli.write_text(f"#!{sys.executable} -I\nimport sys\n" + script)
        cli.chmod(0o700)
        replacement = patch.object(delivery, "CODEX", str(cli))
        replacement.start()
        self.addCleanup(replacement.stop)

    def activate_fixture(self, directory):
        location = self.path / ".local"
        bundle = location / "share/company-handover/test.pyz"
        bundle.parent.mkdir(parents=True)
        with patch("release.__file__", str(self.path / "release.py")):
            bundle.write_bytes(pack(directory))
        client = location / "bin/company-handover"
        client.parent.mkdir()
        client.symlink_to(bundle)
        return client

    def test_process_receives_note_and_craft_links_only_on_stdin(self):
        output = self.path / "received"
        self.fake_cli(f"""
import json
from pathlib import Path
body = sys.stdin.read()
Path({str(output)!r}).write_text(json.dumps([sys.argv[1:], body]))
{CLI_ACCEPTS}
print("private output", flush=True)
""")
        note = "Проверь расчёт после изменения ставки."
        self.assertEqual(action(CFG, self.path, "write", KEY, 1000, interactive=True,
                                execute=delivery.submit, read_note=lambda: note), "deliver")
        args, body = json.loads(output.read_text())
        self.assertEqual(args, ["exec", "--skip-git-repo-check", "resume", "--cloud",
                                "--json", KEY[0], "-"])
        self.assertTrue(body.startswith(note + " "))
        self.assertIn("craftdocs://", body)
        self.assertNotIn(CFG["contacts"], body)
        self.assertNotIn(CFG["contacts"], " ".join(args))
        for private in (note, CFG["space"], KEY[1], KEY[2]):
            self.assertIn(private, body)
            self.assertNotIn(private, " ".join(args))
        self.assertEqual(run(self.path, "status"), "recorded")

    def test_only_unambiguous_preflight_busy_releases_the_attempt(self):
        busy = 'print("Error: remote thread already has an active turn", file=sys.stderr)\n'
        self.fake_cli("sys.stdin.read()\n" + busy + "sys.exit(1)\n")
        self.assertEqual(run(self.path, "send", execute=delivery.submit), "busy")
        self.assertEqual(run(self.path, "status"), "ready")
        self.fake_cli("sys.stdin.read()\nprint('started', flush=True)\n" + busy + "sys.exit(1)\n")
        with self.assertRaises(OSError):
            run(self.path, "send", execute=delivery.submit)
        self.assertEqual(run(self.path, "status"), "ready")
        self.assertEqual(action(CFG, self.path, "status", KEY, 1500, interactive=False,
                                execute=None, elapsed=True), "recorded 500")

    def test_private_output_is_not_a_receipt_or_a_rejection(self):
        self.fake_cli("sys.stdin.read()\nprint('private ' * 20000)\nsys.exit(1)\n")
        with self.assertRaises(OSError) as caught:
            run(self.path, "send", execute=delivery.submit)
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(run(self.path, "status"), "ready")

    def test_cloud_start_survives_a_failed_wait_and_allows_a_retry(self):
        header = '{"type":"thread.started","thread_id":"' + KEY[0] + '"}\n'
        self.fake_cli(f"""
sys.stdin.read()
sys.stderr.write('private warning' * 10000)
sys.stdout.write({header!r})
print('{{"type":"turn.started"}}', flush=True)
print('private output' * 10000)
sys.exit(1)
""")
        with self.assertRaises(delivery.StartedWithoutResult):
            run(self.path, "send", execute=delivery.submit)
        self.assertEqual(run(self.path, "status"), "ready")
        self.assertEqual(run(self.path, "send"), "deliver")
        self.assertEqual(run(self.path, "send", execute=self.fail), "recorded")

    def test_only_the_admitted_turn_on_stdout_proves_a_start(self):
        header = '{"type":"thread.started","thread_id":"' + KEY[0] + '"}\n'
        turn = '{"type":"turn.started"}\n'
        for out, err in [
                (header, ''), (turn, ''), ('', header + turn),
                (header, turn), (header + turn[:-1], ''),
                (header.replace(KEY[0], uid(6)) + turn, ''),
                (header + '{"type":"item.completed"}\n' + turn, ''),
                (header + '{"type":"turn.started","text":"private"}\n', ''),
                ('Error: remote thread already has an active turn\n', '')]:
            with self.subTest(stdout=out, stderr=err):
                self.fake_cli(f"sys.stdin.read()\nsys.stdout.write({out!r})\n"
                              f"sys.stderr.write({err!r})\nsys.exit(1)\n")
                with self.assertRaises(delivery.SubmissionUncertain) as failure:
                    delivery.submit(KEY[0], "message")
                self.assertIs(type(failure.exception), delivery.SubmissionUncertain)

    def test_local_directory_refusal_cannot_suppress_a_later_valid_delivery(self):
        error = ("Error: Not inside a trusted directory and "
                 "--skip-git-repo-check was not specified.")
        rejected = f"print({error!r}, file=sys.stderr)\nsys.exit(1)\n"
        self.fake_cli(rejected)
        self.assertEqual(run(self.path, "send", execute=delivery.submit), "unavailable")
        self.assertEqual(run(self.path, "status"), "ready")
        self.fake_cli("print('started', flush=True)\n" + rejected)
        with self.assertRaises(OSError):
            run(self.path, "send", execute=delivery.submit)
        self.assertEqual(run(self.path, "status"), "ready")
        self.assertEqual(action(CFG, self.path, "status", KEY, 1500, interactive=False,
                                execute=None, outcome=True), "uncertain")

    def test_installed_prompt_hides_route_and_note_and_does_not_forward_output(self):
        directory = self.path / "directory.json"
        directory.write_text(json.dumps(CFG))
        source = Path(delivery.__file__).read_text()
        self.fake_cli("body = sys.stdin.read()\n" + CLI_ACCEPTS +
                      "print(body)\nprint('private', file=sys.stderr)\n")
        (self.path / "delivery.py").write_text(source.replace(
            'CODEX = "/usr/local/bin/codex"', f"CODEX = {delivery.CODEX!r}"))
        client = self.activate_fixture(directory)
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        screen = bytearray()

        def expect(prompt):
            while prompt.encode() not in screen:
                self.assertTrue(select.select([master], [], [], 4)[0], screen)
                screen.extend(os.read(master, 4096))

        args = [sys.executable, "-IB", str(client)]
        note = "Сверь два варианта."
        env = {**os.environ, "HOME": str(self.path)}
        # A closed input or outdated invocation must not consume the first
        # attempt. In both cases the next interactive call below can proceed.
        for extra in ((), KEY):
            refusal = subprocess.run([*args, "send", *extra], input=" ".join(KEY) + "\n",
                                     text=True, capture_output=True, start_new_session=True,
                                     env=env, timeout=5)
            self.assertNotEqual(refusal.returncode, 0)
            for private in KEY:
                self.assertNotIn(private, refusal.stdout + refusal.stderr)
        self.assertFalse((self.path / ".local/state/company-handover/handover.sqlite").exists())
        with subprocess.Popen([*args, "write"], stdin=slave, stdout=slave, stderr=slave,
                              start_new_session=True, env=env) as proc:
            try:
                expect("Адреса и параметры: ")
                os.write(master, (" ".join(KEY) + "\n").encode())
                expect("Сообщение коллеге без ссылок: ")
                os.write(master, (note + "\n").encode())
                expect("deliver")
                self.assertEqual(proc.wait(5), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
        for private in [*KEY, note, "private", "craftdocs://"]:
            self.assertNotIn(private.encode(), screen)
        old = subprocess.run([*args, "status", *KEY], capture_output=True, env=env, timeout=5)
        self.assertNotEqual(old.returncode, 0)
        self.assertNotIn(KEY[1].encode(), old.stdout + old.stderr)
        result = subprocess.run([*args, "status"], input=" ".join(KEY), text=True,
                                capture_output=True, env=env, check=True, timeout=5)
        self.assertEqual(result.stdout.strip(), "recorded")
        for ref, state in [(KEY[2], "recorded"), (uid(99), "ready")]:
            route = " ".join([*KEY[:2], ref, "--question"])
            follow_up = subprocess.run([*args, "status"], input=route, text=True,
                                       capture_output=True, env=env, check=True, timeout=5)
            self.assertEqual(follow_up.stdout.strip(), state)
            self.assertEqual(follow_up.stderr, "")

    def failed_client_screen(self, script, admitted=False):
        directory = self.path / "directory.json"
        directory.write_text(json.dumps(CFG))
        self.fake_cli(script)
        code = Path(delivery.__file__).read_text().replace(
            'CODEX = "/usr/local/bin/codex"', f"CODEX = {delivery.CODEX!r}")
        (self.path / "delivery.py").write_text(code)
        client = self.activate_fixture(directory)
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        args = [sys.executable, "-IB", str(client)]
        env = {**os.environ, "HOME": str(self.path)}
        with subprocess.Popen([*args, "send"], stdin=slave, stdout=slave, stderr=slave,
                              start_new_session=True, env=env) as proc:
            try:
                self.assertTrue(select.select([master], [], [], 4)[0])
                self.assertIn("Адреса и параметры", os.read(master, 512).decode())
                os.write(master, (" ".join(KEY) + "\n").encode())
                self.assertEqual(proc.wait(5), 0 if admitted else 1)
                screen = os.read(master, 4096).decode()
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertIn("deliver" if admitted else "Неясно, дошло ли сообщение.", screen)
        self.assertNotRegex(screen, "повтори сообщение|Сверь карточку|К действию|помощи у руководителя")
        for hidden in (*KEY, "private", "blocked", "receipt", "квитанц", "подтверди"):
            self.assertNotIn(hidden, screen)
        check = subprocess.run([*args, "status"], input=" ".join(KEY), text=True,
                               capture_output=True, check=True, env=env, timeout=5)
        self.assertEqual(check.stdout.strip(), "recorded" if admitted else "ready")
        check = subprocess.run([*args, "status"], input=" ".join((*KEY, "--outcome")),
                               text=True, capture_output=True, check=True, env=env, timeout=5)
        self.assertEqual(check.stdout.strip(), "accepted" if admitted else "uncertain")
        return screen

    def test_failed_submission_reports_transport_state_without_instructions(self):
        screen = self.failed_client_screen(
            "print(sys.stdin.read())\nprint('private failure')\nsys.exit(1)\n")
        self.assertEqual(screen.strip(), "Неясно, дошло ли сообщение.")

    def test_retry_across_installed_processes_keeps_one_task_and_private_prompts(self):
        self.failed_client_screen("sys.stdin.read()\nsys.exit(1)\n")
        self.fake_cli("assert sys.stdin.read().count('blockId=') >= 2\n" + CLI_ACCEPTS)
        argv = [sys.executable, "-IB", str(self.path / ".local/bin/company-handover")]
        env = {**os.environ, "HOME": str(self.path)}
        for suffix, wanted in [("", "deliver"), ("", "recorded"), (" --repeat", "deliver")]:
            master, slave = os.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            with subprocess.Popen([*argv, "send"], stdin=slave, stdout=slave, stderr=slave,
                                  start_new_session=True, env=env) as proc:
                try:
                    self.assertTrue(select.select([master], [], [], 4)[0])
                    self.assertIn("Адреса и параметры", os.read(master, 512).decode())
                    os.write(master, (" ".join(KEY) + suffix + "\n").encode())
                    self.assertEqual(proc.wait(5), 0)
                    self.assertEqual(os.read(master, 4096).decode().strip(), wanted)
                finally:
                    if proc.poll() is None:
                        proc.kill()
        check = subprocess.run([*argv, "status"], input=" ".join((*KEY, "--outcome")),
                               text=True, capture_output=True, check=True, env=env, timeout=5)
        self.assertEqual(check.stdout.strip(), "accepted")
        with sqlite3.connect(self.path / ".local/state/company-handover/handover.sqlite") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM handover").fetchone(), (1,))

    def test_packed_client_distinguishes_start_from_result_without_showing_the_reply(self):
        screen = self.failed_client_screen(f"""
sys.stdin.read()
print('private warning', file=sys.stderr)
print('{{"type":"thread.started","thread_id":"{KEY[0]}"}}', flush=True)
print('{{"type":"turn.started"}}', flush=True)
print('private text')
sys.exit(1)
""", admitted=True)
        self.assertEqual(screen.strip(), "deliver")
        self.assertNotIn("Неясно, дошло", screen)

    def test_packed_assignment_and_return_share_the_version_fence_across_processes(self):
        directory = self.path / "directory.json"
        directory.write_text(json.dumps(CFG))
        self.fake_cli(f"""
body = sys.stdin.read()
assert body.count('blockId={KEY[1]}') == 1
assert body.count('blockId=') == (1 if sys.argv[-2] == {KEY[0]!r} else 2)
assert 'Готовое не повторяй' not in body and 'Итог оставь' in body
""" + CLI_ACCEPTS)
        (self.path / "delivery.py").write_text(Path(delivery.__file__).read_text().replace(
            'CODEX = "/usr/local/bin/codex"', f"CODEX = {delivery.CODEX!r}"))
        client = self.activate_fixture(directory)
        argv = [sys.executable, "-IB", str(client)]
        env = {**os.environ, "HOME": str(self.path)}
        card = KEY[1]
        before = f"{KEY[0]} {card} {card} --assign --owner {uid(8)} --revision {REV}"
        after = f"{uid(8)} {card} {KEY[2]} --assign"

        def ready(route):
            status = subprocess.run([*argv, "status"], input=route + "\n", text=True,
                                    capture_output=True, check=True, env=env, timeout=5)
            self.assertRegex(status.stdout, r"^ready [0-9]+\.[a-f0-9]{64}\n$")
            return route + " --snapshot " + status.stdout.strip().split()[1]

        def offer(route):
            master, slave = os.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            with subprocess.Popen([*argv, "send"], stdin=slave, stdout=slave, stderr=slave,
                                  start_new_session=True, env=env) as proc:
                try:
                    self.assertTrue(select.select([master], [], [], 4)[0])
                    self.assertIn("Адреса и параметры", os.read(master, 512).decode())
                    os.write(master, (route + "\n").encode())
                    self.assertEqual(proc.wait(5), 0)
                    return os.read(master, 4096).decode().strip()
                finally:
                    if proc.poll() is None:
                        proc.kill()
        self.assertEqual(offer(ready(before)), "deliver")
        old = ready(before + " --repeat")
        self.assertEqual(offer(ready(after)), "deliver")
        self.assertEqual(offer(old), "unavailable")
        self.assertEqual(offer(ready(after + " --repeat")), "deliver")

    def test_zero_exit_without_turn_still_warns_the_owner_and_retries_same_review(self):
        header = '{"type":"thread.started","thread_id":"' + KEY[0] + '"}\n'
        turn = '{"type":"turn.started"}\n'
        for i, out in enumerate(("", header, turn, header + turn[:-1], "private\n",
                                 header.replace(KEY[0], uid(6)) + turn)):
            with self.subTest(output=out):
                card, link = uid(301+i), uid(401+i)
                request = KEY[0], card, link
                owner = uid(8)
                def offer(op, when, **extra):
                    return action(CFG, self.path, op, request, when, interactive=True,
                                  execute=lambda t, b: delivery.dispatch(t, b, lambda: None),
                                  review=True, owner=owner, revision=REV, **extra)
                self.fake_cli(f"sys.stdin.read()\nsys.stdout.write({out!r})\nsys.exit(0)\n")
                pending = offer("status", 1000)
                with self.assertRaises(delivery.SubmissionUncertain):
                    offer("send", 1000, snapshot=pending.split()[1])
                self.assertEqual(action(CFG, self.path, "status", request, 1700, interactive=False,
                                        execute=None, outcome=True), "uncertain")
                self.assertEqual(action(CFG, self.path, "status", (owner, card, link), 1700,
                                        interactive=False, execute=None, pending_for=KEY[0],
                                        review=True, revision=REV), "ready")
                again = offer("status", 1701)
                self.assertTrue(again.startswith("ready "))
                self.fake_cli(f"sys.stdin.read()\nsys.stdout.write({header + turn!r})\n")
                self.assertEqual(offer("send", 1702, snapshot=again.split()[1]), "deliver")
                self.assertTrue(offer("status", 1703).startswith("recorded "))
                self.assertEqual(action(CFG, self.path, "status", request, 1703, interactive=False,
                                        execute=None, outcome=True), "accepted")
                self.assertEqual(action(CFG, self.path, "status", (owner, card, link), 1703,
                                        interactive=False, execute=None, pending_for=KEY[0],
                                        review=True, revision=REV), "unavailable")

    def test_zero_exit_at_the_terminal_never_claims_success_for_a_missing_event(self):
        screen = self.failed_client_screen("sys.stdin.read()\nsys.exit(0)\n")
        self.assertIn("не сообщил об открытии", screen)

    def test_only_an_explicit_admission_can_finish_a_submission(self):
        for receipt in (None, False, True, "", "success", "private diagnostic"):
            with self.subTest(receipt=receipt):
                with self.assertRaises(delivery.SubmissionUncertain) as error:
                    run(self.path, "send", execute=lambda *_: receipt)
                self.assertNotIn("private", str(error.exception))
                self.assertEqual(run(self.path, "status"), "ready")

    def test_an_old_zero_exit_never_prevents_a_retry_or_restarts_the_clock(self):
        self.assertEqual(run(self.path, "send", execute=lambda *_: "accepted"), "deliver")
        with sqlite3.connect(self.path / "handover.sqlite") as db:
            db.execute("UPDATE delivery_outcome SET result='success'")
        db.close()
        self.assertEqual(action(CFG, self.path, "status", KEY, 1800,
                                interactive=False, execute=None, outcome=True), "uncertain")
        self.assertEqual(run(self.path, "status"), "ready")
        self.assertEqual(run(self.path, "send", now=1801,
                             execute=lambda *_: "accepted"), "deliver")
        self.assertEqual(action(CFG, self.path, "status", KEY, 1802,
                                interactive=False, execute=None, elapsed=True), "recorded 802")

    def test_an_open_chat_without_the_matching_turn_is_not_admission(self):
        screen = self.failed_client_screen(f"""
sys.stdin.read()
print('{{"type":"thread.started","thread_id":"{KEY[0]}"}}', flush=True)
print('{{"type":"turn.started"}}', file=sys.stderr)
sys.exit(1)
""")
        self.assertIn("Неясно", screen)
        self.assertIn("Чат открыт, начало хода неизвестно", screen)

    def test_client_with_no_json_events_cannot_claim_an_open_chat(self):
        screen = self.failed_client_screen(
            "sys.stdin.read()\nprint('private failure', file=sys.stderr)\nsys.exit(1)\n")
        self.assertIn("Клиент не сообщил об открытии чата", screen)

    def test_busy_with_other_diagnostics_is_a_hint_only_and_still_allows_retries(self):
        screen = self.failed_client_screen("""
sys.stdin.read()
sys.stderr.write('private' * 20000 + '\\nError: remote thread already has ')
sys.stderr.flush()
sys.stderr.write('an active turn\\n')
sys.exit(1)
""")
        self.assertIn("Возможно, чат занят", screen)
        self.assertEqual(screen.strip(), "Неясно, дошло ли сообщение. Возможно, чат занят.")

    def test_busy_hint_requires_a_separate_final_line_and_no_stdout(self):
        busy = "Error: remote thread already has an active turn\n"
        header = '{"type":"thread.started","thread_id":"' + KEY[0] + '"}\n'
        for out, err, rc, kind in [
                ("", "private\n" + busy, 1, "active"),
                ("", "private" + busy, 1, "quiet"),
                ("", "private\n" + busy + "\n", 1, "quiet"),
                ("", busy + "private\n", 1, "quiet"),
                ("", "private\n" + busy, 2, "quiet"),
                ("private", busy, 1, "unknown"),
                (header, "private\n" + busy, 1, "opened"),
                (header.replace(KEY[0], uid(6)), "", 1, "unknown"),
                (header[:-1], "", 1, "unknown")]:
            with self.subTest(out=out, err=err, rc=rc):
                self.fake_cli(f"sys.stdin.read()\nsys.stdout.write({out!r})\n"
                              f"sys.stderr.write({err!r})\nsys.exit({rc})\n")
                with self.assertRaises(delivery.SubmissionUncertain) as problem:
                    delivery.submit(KEY[0], "message")
                self.assertEqual(problem.exception.phase, kind)
                self.assertNotIn("private", str(problem.exception))

    def test_two_chats_can_reply_before_the_first_turn_finishes(self):
        """The second worker needs the first caller to return before it can reply."""
        directory = self.path / "directory.json"
        directory.write_text(json.dumps(CFG))
        ready, reply, finished = [self.path / name for name in ("started", "reply", "done")]
        self.fake_cli(f"""
import time
from pathlib import Path
target = sys.argv[-2]
assert sys.stdin.read().count('blockId=') >= 2
print('{{"type":"thread.started","thread_id":"' + target + '"}}', flush=True)
print('{{"type":"turn.started"}}', flush=True)
if target == {KEY[0]!r}:
    Path({str(ready)!r}).touch()
    for i in range(1000):
        if Path({str(reply)!r}).exists():
            break
        time.sleep(0.01)
    print("private" * 30000)
    print("private" * 30000, file=sys.stderr)
    Path({str(finished)!r}).touch()
    sys.exit(1)
else:
    Path({str(reply)!r}).touch()
""")
        code = Path(delivery.__file__).read_text().replace(
            'CODEX = "/usr/local/bin/codex"', f"CODEX = {delivery.CODEX!r}")
        (self.path / "delivery.py").write_text(code)
        client = self.activate_fixture(directory)
        env = {**os.environ, "HOME": str(self.path)}
        def send(key):
            master, slave = os.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            with subprocess.Popen([sys.executable, "-IB", str(client), "send"],
                                  stdin=slave, stdout=slave, stderr=slave,
                                  start_new_session=True, env=env) as proc:
                try:
                    self.assertTrue(select.select([master], [], [], 4)[0])
                    self.assertIn("Адреса и параметры", os.read(master, 512).decode())
                    os.write(master, (" ".join(key) + "\n").encode())
                    self.assertEqual(proc.wait(3), 0)
                    return os.read(master, 4096).decode().strip()
                finally:
                    if proc.poll() is None:
                        reply.touch()
                        proc.kill()
        try:
            self.assertEqual(send(KEY), "deliver")
            self.assertFalse(finished.exists())
            # Only the CLI output reader is still active. It must not hold
            # the chat or the installation while the other side replies.
            import fcntl
            from contextlib import ExitStack
            with ExitStack() as pinned:
                self.assertTrue(delivery.claim_chat(
                    pinned, self.path / ".local/state/company-handover", KEY[0]))
                fd = os.open(client.resolve().parent, os.O_RDONLY | os.O_DIRECTORY)
                pinned.callback(os.close, fd)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(send((uid(6), *KEY[1:])), "deliver")
            for _ in range(200):
                if finished.exists():
                    break
                time.sleep(.01)
            self.assertTrue(ready.exists() and reply.exists() and finished.exists())
            self.assertEqual(send(KEY), "recorded")
            result = action(CFG, self.path / ".local/state/company-handover",
                            "status", KEY, 1000, outcome=True, interactive=False, execute=None)
            self.assertEqual(result, "accepted")
        finally:
            reply.touch()

    def test_native_craft_row_and_clarification_keep_exact_case(self):
        desk = dict(CFG, inbox=uid(61), intake=uid(5))
        row, detail = uid(0xABCF).upper(), uid(0xBFAC)[:-2] + "Ac"
        sent = []
        def send(target, card, source):
            return action(desk, self.path, "send", (target, card, source), 1000,
                          interactive=True, execute=capture(sent))
        self.assertEqual(send(uid(5), desk["inbox"], row), "deliver")
        self.assertEqual(send(uid(5), desk["inbox"], row), "recorded")
        self.assertEqual(send(uid(6), row, detail), "deliver")
        self.assertEqual(send(uid(6), row, detail), "recorded")
        self.assertEqual(len(sent), 2)
        for _, body in sent:
            self.assertIn("&blockId=" + row + ")", body)
            self.assertNotIn(row.lower(), body)
        self.assertIn("&blockId=" + detail + ")", sent[1][-1])

    def test_case_changes_cannot_address_a_reserved_page_or_unregistered_chat(self):
        config = dict(CFG, inbox=uid(61), intake=uid(5), board=uid(0xBE))
        for args in [(uid(6), uid(61).upper(), uid(23)),
                     (uid(6), uid(23), uid(61).upper()),
                     (uid(5), uid(0xBE).upper(), uid(23)),
                     (uid(10).upper(), uid(20), uid(23)),
                     (uid(5), uid(20), uid(0xAC).upper() + " "),
                     (uid(5), uid(20), uid(0xAC).upper()[:-1] + "С")]:
            with self.assertRaises(ValueError):
                action(config, self.path, "status", args, 1000, interactive=False, execute=None)

    def test_two_answers_on_one_case_reach_their_author_once_each(self):
        # A reply has a separate card ID. Only fresh requests use the intake
        # address. The transport receives links, never the human's words.
        config = {**CFG, "inbox": uid(61), "intake": uid(5)}
        author, work = uid(6), uid(72)
        sent = []
        for tick in range(144):
            for question in (uid(90), uid(91)):
                result = action(config, self.path, "send", (author, work, question), tick,
                                interactive=True, execute=capture(sent))
                self.assertEqual(result, "recorded" if tick else "deliver")
        self.assertEqual(len(sent), 2)
        for question, args in zip((uid(90), uid(91)), sent):
            self.assertEqual(args[-2], author)
            self.assertIn("&blockId=" + question, args[-1])
            self.assertIn("&blockId=" + work, args[-1])
            self.assertNotIn(config["inbox"], args[-1])
            self.assertNotIn(config["intake"], args[-1])

    def test_hr_receives_one_employee_link_with_no_automatic_launch(self):
        config = {**CFG, "staff": uid(87), "hr": uid(6), "workguide": uid(91),
                  "inbox": uid(60), "intake": uid(5)}
        sent = []
        def call(recipient, card=uid(87), row=uid(86), op="send"):
            return action(config, self.path, op, (uid(recipient), card, row), 1000,
                          interactive=True, execute=capture(sent))
        for target in (5, 7, 12):
            with self.assertRaises(ValueError):
                call(target)
        for item in (uid(60), uid(87), uid(91)):
            with self.assertRaises(ValueError):
                call(6, row=item)
        self.assertEqual(call(6), "deliver")
        self.assertEqual(call(6), "recorded")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], uid(6))
        self.assertNotIn(uid(91), sent[0][-1])
        self.assertIn("лимит", sent[0][-1])
        for ref in (87, 86):
            self.assertEqual(sent[0][-1].count(uid(ref)), 1)
        for term in ("--env", "resume", "создай", uid(6), config["guide"]):
            self.assertNotIn(term, sent[0][-1])

    def test_uncertain_outcome_retries_without_a_review(self):
        def crash(*_):
            raise OSError()
        with self.assertRaises(OSError):
            run(self.path, "send", execute=crash)
        self.assertEqual(run(self.path, "send", now=9999), "deliver")
        self.assertEqual(run(self.path, "send", now=10000), "recorded")

    def test_executable_missing_before_launch_leaves_only_this_message_pending(self):
        def missing(*_):
            raise FileNotFoundError("missing interactive client")
        other = (*KEY[:2], uid(203))
        self.assertEqual(run(self.path, "send", other), "deliver")
        for op in ("send", "write"):
            with self.subTest(op=op), self.assertRaises(FileNotFoundError):
                action(CFG, self.path, op, KEY, 1000, interactive=True,
                       execute=missing, read_note=lambda: "Что мешает продолжить?")
            self.assertEqual(run(self.path, "status"), "ready")
            self.assertEqual(run(self.path, "status", other), "recorded")
        seen = []
        for t in (1600, 2200):
            run(self.path, "send", now=t, execute=capture(seen))
        self.assertEqual(len(seen), 1)

    def test_real_launch_failure_differs_from_exit_after_start(self):
        absent = self.path / "never-created"
        def not_found(target, body):
            with patch.object(delivery, "CODEX", str(absent)):
                delivery.submit(target, body)
        with self.assertRaises(FileNotFoundError):
            run(self.path, "send", execute=not_found)
        self.assertEqual(run(self.path, "status"), "ready")
        def quit_after_start(target, body):
            subprocess.run([sys.executable, "-I", "-c", "raise SystemExit(7)"],
                           check=True, timeout=4)
        with self.assertRaises(subprocess.CalledProcessError):
            run(self.path, "send", execute=quit_after_start)
        self.assertEqual(run(self.path, "status", now=1600), "ready")

    def test_denied_access_never_becomes_an_automatic_retry(self):
        def denied(*_):
            raise PermissionError("permission denied")
        with self.assertRaises(PermissionError):
            run(self.path, "send", execute=denied)
        self.assertEqual(run(self.path, "status", now=2200), "unavailable")
        self.assertEqual(run(self.path, "send", now=2201, execute=self.fail), "unavailable")

    def test_elapsed_is_time_since_attempt_not_opening_the_editor(self):
        clock = [1000]
        def note():
            clock[0] += 50
            return "Какая причина задержки?"
        def status(now):
            return action(CFG, self.path, "status", KEY, now, interactive=False,
                          execute=None, elapsed=True)
        self.assertEqual(status(1000), "ready")
        action(CFG, self.path, "write", KEY, lambda: clock[0], interactive=True,
               execute=accepted, read_note=note)
        self.assertEqual(status(1649), "recorded 599")
        self.assertEqual(status(1650), "recorded 600")
        self.assertEqual(status(1049), "recorded")
        self.assertEqual(run(self.path, "status", now=1650), "recorded")

    def test_elapsed_for_a_return_does_not_inherit_the_first_job_or_authorize_a_notice(self):
        worker, card, _ = KEY
        first, owner = (worker, card, card), uid(11)
        def age(key):
            return action(CFG, self.path, "status", key, 3500, interactive=False,
                          execute=None, elapsed=True)
        self.assertEqual(action(CFG, self.path, "send", first, 1000, interactive=True,
                                execute=accepted, owner=owner, revision=REV), "deliver")
        self.assertEqual(run(self.path, "send", KEY, 1500), "deliver")  # discussion
        def ambiguous(*_):
            raise delivery.SubmissionUncertain()
        for tick in (3200, 3300):
            status = action(CFG, self.path, "status", KEY, tick, interactive=False,
                            execute=None, assign=True)
            self.assertTrue(status.startswith("ready "))
            with self.assertRaises(delivery.SubmissionUncertain):
                action(CFG, self.path, "send", KEY, tick, interactive=True, execute=ambiguous,
                       assign=True, snapshot=status.split()[1])
        self.assertEqual(age(first), "recorded 2500")
        self.assertEqual(age(KEY), "recorded 300")
        self.assertEqual(action(CFG, self.path, "status", (owner, card, card), 4500,
                                interactive=False, execute=None, pending_for=worker,
                                revision=REV), "unavailable")

    def test_one_notice_to_the_owner_without_resending_or_claiming_the_assignment(self):
        worker, card, _ = KEY
        first = (worker, card, card)
        owner = uid(11)
        out = []
        def direct(op, now):
            return action(CFG, self.path, op, (owner,card,card), now,
                          interactive=True, execute=capture(out),
                          pending_for=worker, revision=REV)
        self.assertEqual(direct("send", 900), "unavailable")
        self.assertEqual(action(CFG, self.path, "send", first, 1000, interactive=True,
                                execute=accepted, owner=owner, revision=REV), "deliver")
        for tick in (999, 1000, 1599):
            self.assertEqual(direct("status", tick), "unavailable")
            self.assertEqual(direct("send", tick), "unavailable")
        self.assertEqual(direct("status", 1600), "ready")
        self.assertEqual(direct("send", 1600), "deliver")
        self.assertEqual(direct("send", 2200), "recorded")
        self.assertEqual(direct("status", 2800), "recorded")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][-2], owner)
        notice = out[0][-1]
        self.assertEqual(notice.count(card), 1)
        for term in (worker, "Возьми", "received", "подтверди", "повтор", "уведомлен"):
            self.assertNotIn(term, notice)
        self.assertEqual(run(self.path, "status", first), "recorded")
        # The owner might take the task later. A warning is not an assignment.
        self.assertEqual(run(self.path, "status", (owner, card, card)), "ready")

    def test_owner_and_card_must_match_the_first_attempt_even_after_status(self):
        worker, card, _ = KEY
        owner = uid(11)
        other = uid(10)
        delivered = []
        def call(op, target, now, **kw):
            return action(CFG, self.path, op, (target, card, card), now,
                          interactive=True, execute=capture(delivered, 0),
                          read_note=lambda: "Посмотри решение.", **kw)
        self.assertEqual(call("write", worker, 1000, owner=owner, revision=REV), "deliver")
        self.assertEqual(call("status", owner, 1600, pending_for=worker, revision=REV), "ready")
        # A different owner, a changed card or a missing revision all cancel the warning.
        for target, rev in [(other, REV), (owner, NEW_REV), (other, NEW_REV), (owner, None)]:
            self.assertEqual(call("send", target, 1601, pending_for=worker, revision=rev),
                             "unavailable")
        # A -> B -> A between checks. A's earlier attempt cannot date the new assignment.
        self.assertEqual(call("send", other, 2000, owner=owner, revision=NEW_REV), "deliver")
        self.assertEqual(call("send", worker, 2200, owner=owner, revision=NEW_REV), "recorded")
        for rev in (REV, NEW_REV):
            self.assertEqual(call("send", owner, 2201, pending_for=worker, revision=rev),
                             "unavailable")
        self.assertEqual(delivered, [worker, other])

    def test_old_attempt_cannot_gain_permission_to_notify_by_rereading(self):
        worker, card, _ = KEY
        first = (worker, card, card)
        owner = uid(9)
        self.assertEqual(run(self.path, "send", first), "deliver")
        def block(*_):
            self.fail("unexpected delivery")
        self.assertEqual(action(CFG, self.path, "send", first, 1600, interactive=True,
                                execute=block, owner=owner, revision=REV), "recorded")
        self.assertEqual(action(CFG, self.path, "send", (owner, card, card), 3000,
                                interactive=True, execute=block, pending_for=worker,
                                revision=REV), "unavailable")

    def test_no_return_address_survives_a_failed_launch_or_unknown_date(self):
        worker, card, _ = KEY
        owner = uid(11)
        first = (worker, card, card)
        def missing(*_):
            raise FileNotFoundError()
        def notice():
            return action(CFG, self.path, "status", (owner, card, card), 1900,
                          interactive=False, execute=None, pending_for=worker, revision=REV)
        with self.assertRaises(FileNotFoundError):
            action(CFG, self.path, "send", first, 1000, interactive=True,
                   execute=missing, owner=owner, revision=REV)
        self.assertEqual(notice(), "unavailable")
        self.assertEqual(action(CFG, self.path, "send", first, 1050, interactive=True,
                                execute=accepted, owner=owner, revision=REV), "deliver")
        self.assertEqual(notice(), "ready")
        with sqlite3.connect(self.path / "handover.sqlite") as db:
            db.execute("UPDATE handover SET sent=NULL")
        self.assertEqual(notice(), "unavailable")

    def test_assignment_context_cannot_apply_to_an_inbox_reply_or_an_unknown_contact(self):
        worker, card, _ = KEY
        initial = worker, card, card
        for key, kw in [(KEY, dict(owner=uid(8), revision=REV)),
                        (initial, dict(revision=REV)), (initial, dict(owner=uid(8))),
                        (initial, dict(owner=uid(8), revision="yesterday")),
                        (initial, dict(owner=worker, revision=REV)),
                        (initial, dict(owner=uid(42), revision=REV)),
                        (initial, dict(owner=uid(8), revision=REV, pending_for=uid(7)))]:
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                action(CFG, self.path, "send", key, 1000, interactive=True,
                       execute=lambda *_: self.fail("sent"), **kw)
        self.assertEqual(run(self.path, "status", initial), "ready")

    def test_pending_never_targets_the_worker_or_a_new_unverified_destination(self):
        worker, card, source = KEY
        for target, item, origin, op in [
                (worker,card,worker,"send"), (uid(99),card,worker,"send"),
                (uid(6),card,uid(99),"send"), (uid(6),card,worker,"write"),
                (uid(6),source,worker,"send")]:
            with self.subTest(target=target, item=item, origin=origin, op=op):
                with self.assertRaises(ValueError):
                    action(CFG, self.path, op, (target,card,item), 1600, interactive=True,
                           execute=lambda *_: self.fail("sent"), pending_for=origin)

    def test_new_evidence_and_new_colleagues_are_not_rate_limited(self):
        for i in range(20):
            self.assertEqual(run(self.path, "send", (*KEY[:2], uid(50 + i))), "deliver")
        for i in range(5, 14):
            self.assertEqual(run(self.path, "send", (uid(i), *KEY[1:])), "deliver")

    def test_revision_and_verdict_can_share_a_case_but_not_a_source(self):
        owner, reviewer, case = uid(5), uid(6), uid(101)
        sent = []

        def offer(target, source, note=None):
            return action(CFG, self.path, "write" if note else "send",
                          (target, case, source), 1000, interactive=True,
                          read_note=lambda: note,
                          execute=capture(sent))

        first, revised, initial_review, final_review = map(uid, range(110, 114))
        self.assertEqual(offer(reviewer, first, "Проверь первый вариант."), "deliver")
        self.assertEqual(offer(owner, initial_review), "deliver")
        # Renaming an existing result doesn't create a new address.
        self.assertEqual(offer(reviewer, first, "Проверь второй вариант."), "recorded")
        # The review target can be a precise change note on the same case.
        self.assertEqual(offer(reviewer, revised), "deliver")
        self.assertEqual(offer(reviewer, revised, "Посмотри правку."), "recorded")
        self.assertEqual(offer(owner, final_review, "Замечание снято."), "deliver")
        for _ in range(144):
            for recipient, source in ((reviewer, first), (owner, initial_review),
                                      (reviewer, revised), (owner, final_review)):
                self.assertEqual(offer(recipient, source), "recorded")
        self.assertEqual([who for who, _ in sent], [reviewer, owner, reviewer, owner])
        for (_, body), source in zip(sent, (first, initial_review, revised, final_review)):
            self.assertIn("&blockId=" + case, body)
            self.assertIn("&blockId=" + source, body)

    def test_existing_receipt_survives_the_upgrade(self):
        run(self.path, "send")
        with sqlite3.connect(self.path / "handover.sqlite") as db:
            db.execute("UPDATE handover SET taken=1045")
        self.assertEqual(run(self.path, "status"), "recorded")

    def test_request_reaches_product_without_a_board_card(self):
        desk = {**CFG, "inbox": uid(61), "intake": uid(5)}
        notes = []

        def offer(source, op="send"):
            key = (desk["intake"], desk["inbox"], source)
            return action(desk, self.path, op, key, 1000, interactive=True,
                          execute=capture(notes, 1))

        self.assertEqual(offer(uid(62), "status"), "ready")
        self.assertEqual(offer(uid(62)), "deliver")
        for _ in range(144):
            self.assertEqual(offer(uid(62)), "recorded")
        self.assertEqual(offer(uid(63)), "deliver")
        self.assertEqual(len(notes), 2)
        for i, note in enumerate(notes):
            for token in ("Входящих", "открой", "обращение", "в его карточке",
                          uid(62 + i), desk["inbox"]):
                self.assertIn(token, note)
            for token in (desk["intake"], desk["guide"], "минут", "распис", "recorded",
                          "рядом", "новое сообщение", "подтверди получение"):
                self.assertNotIn(token, note)
        self.assertEqual(run(self.path, "send"), "deliver")

    def test_request_then_followup_on_same_case_can_reach_a_different_owner(self):
        desk = {**CFG, "inbox": uid(61), "intake": uid(5)}
        notice = []
        case, detail = uid(62), uid(63)
        def offered(key):
            return action(desk, self.path, "send", key, 1000, interactive=True,
                          execute=capture(notice))
        original = desk["intake"], desk["inbox"], case
        clarification = uid(6), case, detail
        self.assertEqual(offered(original), "deliver")
        self.assertEqual(offered(clarification), "deliver")
        self.assertEqual(offered(original), "recorded")
        self.assertEqual(offered(clarification), "recorded")
        self.assertEqual([item[0] for item in notice], [desk["intake"], uid(6)])
        self.assertIn(case, notice[0][1])
        self.assertNotIn(detail, notice[0][1])
        self.assertIn(detail, notice[1][1])
        self.assertIn(case, notice[1][1])

    def test_intake_replacement_and_unrelated_links(self):
        desk = {**CFG, "inbox": uid(61), "intake": uid(5)}
        for patch in [{"inbox": uid(61)}, {"intake": uid(5)}, {"inbox": uid(4), "intake": uid(5)},
                      {"inbox": uid(61), "intake": uid(99)}]:
            with self.assertRaises(ValueError):
                validate({**CFG, **patch})

        def check(key):
            return action(desk, self.path, "status", key, 1000, interactive=True, execute=None)

        for key in [(uid(6), uid(61), uid(62)), (uid(5), uid(61), uid(61)),
                    (uid(5), uid(20), uid(61)), (uid(5), uid(61), uid(3))]:
            with self.assertRaises(ValueError):
                check(key)
        desk["intake"] = uid(6)
        with self.assertRaises(ValueError):
            check((uid(5), uid(61), uid(62)))
        self.assertEqual(check((uid(6), uid(61), uid(62))), "ready")

    def test_colleague_writes_a_question_without_a_shell_or_a_receipt(self):
        note = "Маржа меняется, если учесть отмены. Проверь, при каком объёме она положительна?"
        calls = []
        def write():
            return action(CFG, self.path, "write", KEY, 1000, interactive=True,
                          read_note=lambda: note, execute=capture(calls))
        self.assertEqual(write(), "deliver")
        args, = calls
        self.assertEqual(args[-2], KEY[0])
        self.assertTrue(args[-1].startswith(note + " "))
        self.assertNotIn(CFG["contacts"], args[-1])
        for ref in KEY[1:]:
            self.assertEqual(args[-1].count(ref), 1)
        self.assertNotIn("Передаю тебе", args[-1])
        self.assertEqual(run(self.path, "send"), "recorded")
        self.assertEqual(action(CFG, self.path, "write", KEY, 1010, interactive=True,
                                read_note=lambda: self.fail("duplicate input"), execute=None), "recorded")
        with sqlite3.connect(self.path / "handover.sqlite") as db:
            self.assertNotIn(note, "".join(db.iterdump()))

    def test_rejected_note_never_consumes_the_delivery(self):
        for note in ("", "   ", "нет\nещё", "a" * 501, "-V", "/status", "https://example.org",
                     "[пример]", "<body>", "текст\x1b", "www.example.org"):
            with self.assertRaises(ValueError):
                action(CFG, self.path, "write", KEY, 1000, interactive=True,
                       read_note=lambda: note, execute=None)
        self.assertEqual(run(self.path, "status"), "ready")
        with self.assertRaises(ValueError):
            action({**CFG, "inbox": KEY[1], "intake": KEY[0]}, self.path, "write", KEY, 1000,
                   interactive=True, read_note=lambda: self.fail("inbox copied"), execute=None)
        with self.assertRaises(ValueError):
            action(CFG, self.path, "write", KEY, 1000, interactive=False, execute=None)
        self.assertEqual(run(self.path, "status"), "ready")

    def test_delivery_during_composition_does_not_send_twice(self):
        def compose():
            self.assertEqual(run(self.path, "send"), "deliver")
            return "Проверь результат, пожалуйста."
        self.assertEqual(action(CFG, self.path, "write", KEY, 1000, interactive=True,
                                read_note=compose, execute=None), "recorded")

    def test_pause_while_writing_keeps_the_attempt_open(self):
        def compose():
            (self.path / "paused").touch()
            return "Посмотри новые данные."
        self.assertEqual(action(CFG, self.path, "write", KEY, 1000, interactive=True,
                                read_note=compose, execute=None), "paused")
        self.assertEqual(run(self.path, "status"), "ready")

    def test_destinations_and_inputs(self):
        for value in ("x", " ", uid(99), "--help", "../../outside", uid(5) + "\n"):
            with self.assertRaises(ValueError):
                run(self.path, "send", (value, *KEY[1:]))
        for card in (CFG["guide"], CFG["board"], CFG["contacts"], "x"):
            with self.assertRaises(ValueError):
                run(self.path, "send", (KEY[0], card, KEY[2]))
            with self.assertRaises(ValueError):
                run(self.path, "send", (*KEY[:2], card))
        for contacts in (CFG["guide"], CFG["board"]):
            with self.assertRaises(ValueError):
                validate({**CFG, "contacts": contacts})
        for channels in ([], [uid(5), uid(5)], [uid(5), "HR"], {uid(5): "HR"}):
            with self.assertRaises(ValueError):
                validate({**CFG, "channels": channels})
        with self.assertRaises(ValueError):
            validate({**CFG, "roles": {uid(5): "HR"}})
        with self.assertRaises(ValueError):
            action(CFG, self.path, "send", KEY, 1000, interactive=False, execute=None)

    def test_only_existing_contact_and_no_arbitrary_prompt(self):
        calls = []
        run(self.path, "send", execute=capture(calls))
        target, body = calls.pop()
        self.assertEqual(target, KEY[0])
        for item in KEY[1:]:
            self.assertIn(item, body)
        first = KEY[:2] + (KEY[1],)
        run(self.path, "send", first, execute=capture(calls))
        _, initial = calls.pop()
        self.assertEqual(initial.count(KEY[1]), 1)
        self.assertNotIn(KEY[2], initial)
        self.assertNotIn("новый результат", initial)
        self.assertIn("[материал]", body)
        for notice in (initial, body):
            self.assertNotIn(CFG["contacts"], notice)
            self.assertNotIn("[Контакты]", notice)
            self.assertNotIn("сразу напиши", notice)
            for item in (KEY[0], CFG["guide"], "take", "компан", "смен", "распис",
                         "минут", "подтверди", "клиент", "blocked", "goal", "дежур",
                         "recorded", "ready"):
                self.assertNotIn(item, notice.casefold())

    def test_the_return_address_is_the_card_not_the_private_chat_or_the_material(self):
        # A receiver may see only the notification. No forwarding of replies
        # and no second action to announce that the message arrived.
        desk = dict(CFG, inbox=uid(61), intake=uid(5), workguide=uid(62))
        notices = []
        for offset, (op, same) in enumerate([("send", True), ("send", False),
                                             ("write", True), ("write", False)]):
            card = uid(80 + offset)
            source = card if same else uid(100 + offset)
            key = uid(6), card, source
            def offer():
                return action(desk, self.path, op, key, 1000, interactive=True,
                              read_note=lambda: "Сверь две оценки на вымышленных данных.",
                              execute=capture(notices, 1))
            self.assertEqual(offer(), "deliver")
            self.assertEqual(offer(), "recorded")
            notice = notices[-1]
            address = f'craftdocs://open?spaceId={CFG["space"]}&blockId={card}'
            self.assertIn("в [рабочей карточке](" + address + ")", notice)
            self.assertEqual(notice.count(card), 1)
            self.assertEqual(notice.count(source), 1)
            self.assertIn("оставь", notice.casefold())
            self.assertNotIn("Если ты исполнитель", notice)
            self.assertNotIn("Если нужно решение владельца", notice)
            self.assertNotIn("сверь назначение", notice.casefold())
            self.assertNotRegex(notice.casefold(), r"квитанц|подтверди|отправляли|получил|дошло ли")
            self.assertNotIn("причину задержки", notice)
            self.assertNotIn(desk["workguide"], notice)
            self.assertNotIn("отчитайся", notice.casefold())
            self.assertNotIn("получение", notice.casefold())
            self.assertNotIn("личном чате", notice.casefold())
        self.assertEqual(len(notices), 4)

    def test_continuation_and_request_for_help_do_not_assume_a_new_assignment(self):
        for note in ("Продолжи дело.", "Помоги со сметой."):
            for source in (KEY[1], KEY[2]):
                with self.subTest(note=note, source=source):
                    human = delivery.message(CFG, KEY[0], KEY[1], source, note)
                    fallback = delivery.message(CFG, KEY[0], KEY[1], source)
                    self.assertTrue(human.startswith(note + " "))
                    for msg in (human, fallback):
                        self.assertNotIn("\n", msg)
                        self.assertNotIn("отметь начало", msg)
                        self.assertNotIn("Возьми задачу", msg)
                        self.assertNotRegex(msg.casefold(), "получил|подтверди|доставк")
                        self.assertEqual(msg.count("craftdocs://"), 1 if source == KEY[1] else 2)

    def test_sender_and_backup_end_the_note_at_the_requested_result(self):
        for source in (KEY[1], KEY[2]):
            for note in (None, "Проверь материал.", "🟢" * 500):
                with self.subTest(source=source, note_length=len(note or "")):
                    body = delivery.message(CFG, KEY[0], KEY[1], source, note)
                    base = f'craftdocs://open?spaceId={CFG["space"]}&blockId='
                    lead = note + " " if note else ""
                    if source != KEY[1]:
                        ref = f'({base}{source})'
                        lead += f"[Материал]{ref}. " if note else f"Посмотри [материал]{ref}. "
                    elif not note:
                        lead = "Выполни поручение. "
                    expected = lead + f'Итог оставь в [рабочей карточке]({base}{KEY[1]}).'
                    self.assertEqual(body, expected)
                    self.assertLessEqual(len(body.encode("utf-8")), 4096)
        desk = dict(CFG, inbox=uid(61), intake=KEY[0], workguide=uid(62))
        self.assertNotIn("К действию", delivery.message(desk, KEY[0], desk["inbox"], KEY[2]))
        self.assertNotIn("К действию", delivery.message(desk, *KEY, question=True))

    def test_actual_direct_and_backup_review_request_only_the_verdict(self):
        for index, op in enumerate(("write", "send")):
            key = KEY[0], uid(110 + index), KEY[2]
            sent = []
            options = dict(review=True, revision=REV, owner=uid(7), interactive=True)
            kind, ticket = action(CFG, self.path, "status", key, 1000,
                                  execute=None, **options).split()
            self.assertEqual(kind, "ready")
            ask = "Нужны ли правки?"
            self.assertEqual(action(CFG, self.path, op, key, 1001, snapshot=ticket,
                                    read_note=lambda: ask, execute=capture(sent, 1),
                                    **options), "deliver")
            base = f'craftdocs://open?spaceId={CFG["space"]}&blockId='
            lead = ask + " [Материал]" if op == "write" else "Проверь [результат]"
            self.assertEqual(sent, [f'{lead}({base}{key[2]}). '
                                    f'Заключение оставь в [рабочей карточке]({base}{key[1]}).'])

    def test_inbox_question_needs_two_links_and_no_new_assignment(self):
        desk = dict(CFG, inbox=uid(61), intake=uid(5), workguide=uid(62))
        calls = []

        def offer(op, key=KEY, **kwargs):
            return action(desk, self.path, op, key, 1000, interactive=True,
                          execute=capture(calls), **kwargs)

        self.assertEqual(offer("status", question=True), "ready")
        self.assertEqual(offer("send", question=True), "deliver")
        self.assertEqual(offer("status"), "recorded")
        self.assertEqual(offer("send"), "recorded")
        self.assertEqual(offer("send", question=True), "recorded")
        self.assertEqual(len(calls), 1)
        target, text = calls[0]
        self.assertEqual(target, KEY[0])
        base = f'craftdocs://open?spaceId={CFG["space"]}&blockId='
        self.assertIn(f'[обращении]({base}{KEY[1]})', text)
        self.assertIn(f'[вопрос]({base}{KEY[2]})', text)
        self.assertEqual(text.count("craftdocs://"), 2)
        self.assertIn("свяжи ответ с вопросом", text)
        for token in ("исполнитель", "владельц", "отметь", "отправляли",
                      "подтверди", "задач", KEY[0], "команд", "получен"):
            self.assertNotIn(token, text.casefold())
        # Switching the template on a previously submitted message cannot resend it.
        another = KEY[:2] + (uid(74),)
        self.assertEqual(offer("send", another), "deliver")
        self.assertEqual(offer("send", another, question=True), "recorded")

    def test_inbox_question_cannot_replace_an_assignment_or_a_desk_message(self):
        desk = dict(CFG, inbox=uid(61), intake=uid(5), workguide=uid(62),
                    staff=uid(63), hr=uid(7))
        for op, key, extra in [
            ("send", KEY[:2] + (KEY[1],), {}),
            ("send", (uid(5), desk["inbox"], uid(64)), {}),
            ("send", (uid(7), desk["staff"], uid(64)), {}),
            ("write", KEY, {}),
            ("send", KEY, {"pending_for": uid(6), "revision": REV}),
            ("send", (uid(88), KEY[1], KEY[2]), {}),
        ]:
            with self.subTest(op=op, key=key), self.assertRaises(ValueError):
                action(desk, self.path, op, key, 1000, interactive=True,
                       execute=lambda *_: self.fail("unexpected call"),
                       question=True, read_note=lambda: "Проверь.", **extra)
        self.assertEqual(run(self.path, "status"), "ready")

    def test_intake_does_not_forward_internal_routing_rules(self):
        desk = dict(CFG, inbox=uid(61), intake=uid(5), workguide=uid(62),
                    staff=uid(63), hr=uid(7))
        for body in (delivery.message(desk, desk["intake"], desk["inbox"], uid(70)),
                     delivery.message(desk, *KEY, question=True),
                     delivery.message(desk, desk["hr"], desk["staff"], uid(70))):
            self.assertNotRegex(body.casefold(), "поручаешь|повтор|сверь сделанное|сверь прежние")
            self.assertEqual(body.count("craftdocs://"), 2)
            self.assertNotIn(desk["workguide"], body)
            self.assertLessEqual(len(body.split()), 24)

    def test_new_request_or_staff_record_does_not_ask_for_an_extra_message(self):
        desk = dict(CFG, inbox=uid(61), intake=uid(5), workguide=uid(62),
                    staff=uid(63), hr=uid(7))
        for key in (("intake", "inbox"), ("hr", "staff")):
            body = delivery.message(desk, desk[key[0]], desk[key[1]], uid(70))
            self.assertNotIn("при передаче на решение", body)
            self.assertNotIn("отметь начало", body)
            self.assertEqual(body.count(uid(70)), 1)

    def test_task_can_live_in_a_different_document_from_the_board(self):
        sent = []
        run(self.path, "send", execute=capture(sent, 1))
        self.assertNotIn(CFG["contacts"], sent[0])
        for ref in KEY[1:]:
            self.assertIn(f'craftdocs://open?spaceId={CFG["space"]}&blockId={ref}', sent[0])
        self.assertNotIn("documentId", sent[0])
        self.assertNotIn("новый результат", sent[0])

    def test_direct_and_reserve_do_not_append_the_employee_guide(self):
        desk = dict(CFG, inbox=uid(61), intake=uid(5), workguide=uid(62))
        sent = []
        def send(card, source):
            return action(desk, self.path, "send", (uid(5), card, source), 1000,
                          interactive=True, execute=capture(sent, 1))
        self.assertEqual(send(desk["inbox"], uid(63)), "deliver")
        self.assertIn("ссылку на задачу", sent[0])
        self.assertNotIn(desk["workguide"], sent[0])
        self.assertNotIn(desk["guide"], sent[0])
        self.assertEqual(send(*KEY[1:]), "deliver")
        self.assertEqual(action(desk, self.path, "write", (uid(5), uid(72), uid(73)), 1000,
                                interactive=True, read_note=lambda: "Проверь версию.",
                                execute=capture(sent, 1)), "deliver")
        for note in sent:
            self.assertNotIn(desk["workguide"], note)
            self.assertNotIn(desk["contacts"], note)
            self.assertNotIn(desk["guide"], note)
            self.assertNotIn(KEY[0], note)
        for key in ("guide", "contacts", "board", "inbox"):
            with self.assertRaises(ValueError):
                validate(dict(desk, workguide=desk[key]))
        for a, b in [(uid(62), uid(63)), (uid(63), uid(62))]:
            with self.assertRaises(ValueError):
                send(a, b)

    def test_contacts_can_move_without_resetting_delivery_history(self):
        sent = []
        changed = {**CFG, "contacts": uid(88)}
        action(changed, self.path, "send", KEY, 1050, interactive=True,
               execute=capture(sent, 1))
        self.assertNotIn(changed["contacts"], sent[0])
        self.assertNotIn(CFG["contacts"], sent[0])
        self.assertEqual(run(self.path, "status"), "recorded")
        with sqlite3.connect(self.path / "handover.sqlite") as db:
            self.assertNotIn("https", "".join(db.iterdump()))

    def test_stop_switch_does_not_delete_existing_work(self):
        run(self.path, "send")
        (self.path / "paused").touch()
        self.assertEqual(run(self.path, "send"), "paused")
        self.assertEqual(run(self.path, "status"), "recorded")

    def test_private_build_has_only_executable_and_directory(self):
        config = self.path / "config.json"
        config.write_text(json.dumps(CFG))
        binary = pack(config)
        self.assertEqual(binary, pack(config))
        with zipfile.ZipFile(io.BytesIO(binary)) as archive:
            self.assertEqual(set(archive.namelist()), {"__main__.py", "directory.json"})
            self.assertEqual(json.loads(archive.read("directory.json")), CFG)
            entry = archive.read("__main__.py")
            self.assertEqual(entry, Path(delivery.__file__).read_bytes())
            for outside in (b"account/rateLimits", b"window_budget", b"window_runner",
                            b"mcp__codex_apps__craft", b"review-tools.js"):
                self.assertNotIn(outside, entry)

    def test_client_accepts_only_handoff_actions(self):
        config = self.path / "config.json"
        config.write_text(json.dumps(CFG))
        client = self.path / "client.pyz"
        client.write_bytes(pack(config))
        args = [sys.executable, "-I", str(client)]
        result = subprocess.run([*args, "capacity"], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"invalid choice", result.stderr)
        self.assertEqual(result.stdout, b"")
        help_page = subprocess.check_output([*args, "--help"], text=True)
        self.assertIn("{status,send,write,check}", help_page)
        self.assertNotIn("capacity", help_page)

    def test_update_and_rollback_keep_attempts_without_restoring_revoked_addresses(self):
        home = self.path / "home"
        home.mkdir()
        state = home / ".local" / "state" / "company-handover"
        client = home / ".local" / "bin" / "company-handover"
        release = Path(__file__).resolve().parents[1] / "lib" / "channel" / "release.py"
        env = {**os.environ, "HOME": str(home)}
        config = self.path / "roster.json"
        # The VM installation uses a fixed Codex path. The test checks a
        # disposable build against a local executable, without invoking it.
        source = (release.parent / "delivery.py").read_text()
        isolated = source.replace('CODEX = "/usr/local/bin/codex"',
                                  f"CODEX = {sys.executable!r}")
        self.assertNotEqual(source, isolated)
        (self.path / "delivery.py").write_text(isolated)

        def build(cfg):
            config.write_text(json.dumps(cfg))
            with patch("release.__file__", str(self.path / "release.py")):
                return pack(config)

        def install(payload, *, expected=None, succeeds=True, contacts=None):
            digest = expected or hashlib.sha256(payload).hexdigest()
            previous = subprocess.check_output([sys.executable, "-IB", str(release), "current"],
                                               text=True, env=env, timeout=5).strip()
            change = ["--contacts", contact_hash(contacts)] if contacts else []
            proc = subprocess.run([sys.executable, "-IB", str(release), "install", digest, previous,
                                   *change],
                                  input=payload, capture_output=True, env=env, timeout=8)
            self.assertEqual(proc.returncode == 0, succeeds, proc.stderr)
            if succeeds:
                self.assertTrue(client.is_symlink())
                self.assertEqual(client.resolve().stem, digest)

        def status(key=KEY):
            return subprocess.run([sys.executable, "-IB", str(client), "status"], input=" ".join(key),
                                  text=True, capture_output=True, env=env, timeout=5)

        active = {**CFG, "channels": CFG["channels"][:-1]}
        former = (CFG["channels"][-1], *KEY[1:])
        initial = build(CFG)
        install(initial)
        self.assertEqual(status().stdout.strip(), "ready")
        self.assertEqual(run(state, "send"), "deliver")
        measured = status((*KEY, "--elapsed"))
        self.assertEqual(measured.returncode, 0)
        self.assertRegex(measured.stdout.strip(), r"^recorded [0-9]+$")
        worker, card, _ = KEY
        owner = uid(10)
        self.assertEqual(action(CFG, state, "send", (worker, card, card), 1000,
                                interactive=True, execute=accepted, owner=owner,
                                revision=REV), "deliver")
        def notice(stamp):
            return status([owner, card, card, "--pending-for", worker, "--revision", stamp])
        self.assertEqual(notice(REV).stdout.strip(), "ready")
        self.assertEqual(notice(NEW_REV).stdout.strip(), "unavailable")
        self.assertEqual(status([owner, card, card, "--pending-for", worker]).stdout.strip(),
                         "unavailable")
        self.assertNotEqual(notice("not-a-time").returncode, 0)
        self.assertEqual(status([worker, card, card, "--owner", owner, "--revision", REV])
                         .stdout.strip(), "recorded")
        review, source = uid(211), uid(212)
        def uncertain(*_):
            raise delivery.SubmissionUncertain()
        ticket = action(CFG, state, "status", (worker, review, source), 1199,
                        interactive=False, execute=None, review=True, owner=owner, revision=REV)
        self.assertTrue(ticket.startswith("ready "))
        with self.assertRaises(delivery.SubmissionUncertain):
            action(CFG, state, "send", (worker, review, source), 1200,
                   interactive=True, execute=uncertain, review=True,
                   owner=owner, revision=REV, snapshot=ticket.split()[1])
        route = [owner, review, source, "--review", "--pending-for", worker, "--revision", REV]
        self.assertEqual(status(route).stdout.strip(), "ready")
        self.assertEqual(status(route[:-1] + [NEW_REV]).stdout.strip(), "unavailable")
        invalid = subprocess.run([sys.executable, "-IB", str(client), "send", *KEY,
                                  "--elapsed"], env=env, capture_output=True, timeout=5)
        self.assertNotEqual(invalid.returncode, 0)
        after = {**active, "contacts": uid(30)}
        updated = build(after)
        install(updated, contacts=after)
        self.assertEqual(status().stdout.strip(), "recorded")
        self.assertEqual(notice(REV).stdout.strip(), "ready")
        self.assertEqual(status(route).stdout.strip(), "ready")
        self.assertNotEqual(status(former).returncode, 0)
        install(updated + b"damaged", expected=hashlib.sha256(updated).hexdigest(), succeeds=False)
        self.assertEqual(client.read_bytes(), updated)
        (self.path / "delivery.py").write_text('raise SystemExit(1)\n')
        broken = build(active)
        install(broken, succeeds=False)
        self.assertEqual(client.read_bytes(), updated)
        self.assertFalse((client.resolve().parent /
                          (hashlib.sha256(broken).hexdigest() + ".pyz")).exists())
        (self.path / "delivery.py").write_text(isolated)
        # Rebuild the earlier configuration with the current grants.
        install(build(active), contacts=active)
        self.assertEqual(status().stdout.strip(), "recorded")
        self.assertNotEqual(status(former).returncode, 0)
        install(updated, contacts=after)
        self.assertEqual(status().stdout.strip(), "recorded")


if __name__ == "__main__":
    unittest.main()
