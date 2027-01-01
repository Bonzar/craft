"""Use two local pipes and a fake CLI. No network, user data or VM."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import message

def uid(i):
    return "00000000-0000-0000-0000-" + str(i).zfill(12)

request = dict(thread=uid(1), space=uid(2), card=uid(3), source=uid(4),
               text="Автор. Проверь итог за неделю. Что не помещается?")
start = '{"type":"thread.started","thread_id":"' + uid(1) + '"}\n'
turn = '{"type":"turn.started"}\n'

class Direct(unittest.TestCase):
    def run_cli(self, out="", err="", code=0, fields=None):
        actual = subprocess.Popen
        def fake(argv, **kw):
            self.assertEqual(argv, ["ssh", "-T", "-F", "/workspace/.craft-ssh/config",
                                    "craft-vm", "/usr/local/bin/codex", "exec",
                                    "--skip-git-repo-check", "resume", "--cloud",
                                    "--json", uid(1), "-"])
            self.assertEqual(kw, dict(stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE))
            self.assertNotIn(request["text"], " ".join(argv))
            program = ("import sys\n"
                       "text = sys.stdin.buffer.read()\n"
                       "assert text.decode() == " + repr(message.format_message(fields or request)) + "\n"
                       "sys.stderr.write(" + repr(err) + ")\n"
                       "sys.stdout.write(" + repr(out) + ")\n"
                       "sys.stdout.buffer.flush()\n"
                       "sys.stdout.write('X' * " + str(300000 if out else 0) + ")\n"
                       "sys.exit(" + str(code) + ")\n")
            return actual([sys.executable,"-IBc",program], **kw)
        capture = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            with patch.object(message.subprocess, "Popen", fake), contextlib.redirect_stdout(capture):
                result = message.send(fields or request)
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual(capture.getvalue(), "accepted\n" if result=="accepted" else "")
        return result

    def test_send_only_the_request_and_links(self):
        base = "craftdocs://open?spaceId=" + uid(2) + "&blockId="
        self.assertEqual(message.format_message(request), request["text"] +
                         "\n[Задача](" + base + uid(3) + ") · [Материал](" + base + uid(4) + ")")
        single = dict(request, source=request["card"])
        self.assertEqual(message.format_message(single), request["text"] + "\n[Задача](" + base + uid(3) + ")")
        self.assertEqual(self.run_cli(start+turn, fields=single), "accepted")

    def test_admission_is_immediate_private_and_separate_from_completion(self):
        for code in (0,1,255):
            self.assertEqual(self.run_cli(start+turn+'{"text":"private"}\n',"warning\n",code),"accepted")

    def test_only_the_addressed_thread_and_the_start_of_its_new_turn_count(self):
        self.assertEqual(self.run_cli(),"unknown")
        self.assertEqual(self.run_cli(start),"unknown")
        self.assertEqual(self.run_cli(turn),"unknown")
        self.assertEqual(self.run_cli("x"+start+turn),"unknown")
        self.assertEqual(self.run_cli(start.replace(uid(1),uid(8))+turn),"wrong-target")

    def test_temporary_errors_are_distinct_from_denied_or_incompatible(self):
        for diag,code,expected in [
            ("Error: remote thread already has an active turn\n",1,"busy"),
            ("Connection reset by host\n",255,"disconnected"),
            ("Permission denied (publickey).\n",255,"denied"),
            ("error: unexpected argument '--cloud' found\n",2,"unsupported"),
            ("403 Forbidden\n",1,"denied"),
            ("Host key verification failed.\n",255,"denied"),
            ("fatal diagnostic\n",1,"stopped")]:
            self.assertEqual(self.run_cli("",diag,code), expected)

    def test_no_input_can_add_a_second_command_or_choose_a_local_session(self):
        with patch.object(message.subprocess,"Popen") as proc:
            for k in ("thread","card","source","space"):
                for val in ("--last",uid(2)+"\n",None,"",".","bad #!/bin/sh",uid(1)+";id"):
                    with self.assertRaises(ValueError):
                        message.send(dict(request, **{k:val}))
            for t in ("", "a\nb","/stop","x"*501,"https://example.org/","[ref]", "x\tz", "x\u202ey"):
                with self.assertRaises(ValueError): message.send(dict(request,text=t))
            with self.assertRaises(ValueError): message.send(dict(request,args=["--last"]))
            proc.assert_not_called()

    def test_conversation_sends_unchanged_text_and_no_internal_references(self):
        note = dict(thread=uid(1), text="Автор. Нужен разговор о переносе. Когда удобно?")
        self.assertEqual(message.format_message(note), note["text"])
        self.assertEqual(self.run_cli(start+turn, fields=note), "accepted")
        for key in ("card", "source", "space"):
            with self.assertRaises(ValueError):
                message.format_message({**note,key:uid(7)})

    def test_reject_duplicate_keys(self):
        with self.assertRaises(ValueError):
            message.parse(json.dumps(request)[:-1] + ',"thread":"' + uid(1) + '"}')

if __name__ == "__main__":
    unittest.main()
