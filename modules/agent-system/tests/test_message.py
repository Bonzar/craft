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

profile = ("/example/client.conf", "example-host", "/example/bin/codex")

class Direct(unittest.TestCase):
    def test_link_only_notice_has_one_label_and_the_attributed_author(self):
        for kind, label in [("consult", "Вопрос о готовности"), ("clarify", "Уточнение")]:
            body = dict(thread=uid(1), space=uid(2), source=uid(3), author="Янтарь", notice=kind)
            self.assertEqual(message.format_message(body),
                             f"Янтарь · [{label}](craftdocs://open?spaceId={uid(2)}&blockId={uid(3)})")
            for change in ({"text": "Start now"}, {"notice": "assign"}, {"notice": []},
                           {"author": "A\nB"}, {"author": "link](https://example.test)"},
                           {"source": "bad"}, {"card": uid(3)}, {"author": ""}):
                with self.assertRaises(ValueError):
                    message.format_message({**body, **change})

    def test_profile_is_supplied_separately_and_cannot_contain_command_text(self):
        with patch.object(message.subprocess, "Popen") as command:
            for arg in [(), ("/a", "host"), ("/a","host","/a/codex","extra"),
                        ("/a","host;other","/a/codex"), ("/a","-t","/a/codex"),
                        ("../config","host","/a/codex"),("/a","host","/../codex"),
                        ("/a","host","/a/other"),("/a","h","/a/codex;date"),
                        ("/a","host","/a/codex\n")]:
                with self.assertRaises(ValueError):
                    message.send(request,arg)
            with self.assertRaises(ValueError):
                message.send(dict(request,profile=profile),profile)
            command.assert_not_called()

    def test_remote_codex_name_is_explicit_and_never_guessed_after_failure(self):
        named = (*profile[:2], "codex")
        self.assertEqual(self.run_cli(start+turn, cli_profile=named), "accepted")
        for code in (126, 127):
            self.assertEqual(self.run_cli(code=code, cli_profile=named), "stopped command")
            self.assertEqual(self.run_cli(start, code=code, cli_profile=named), "unknown")
        self.assertEqual(self.run_cli(err="codex: command not found", code=127), "stopped command")
        with patch.object(message.subprocess, "Popen") as process:
            for cli in ("./codex", "bin/codex", "Codex", "codex ", "codex\n", "other", ""):
                with self.assertRaises(ValueError):
                    message.send(request, (*profile[:2], cli))
            process.assert_not_called()

    def run_cli(self, out="", err="", code=0, fields=None, *, flood=True, cli_profile=profile):
        actual = subprocess.Popen
        def fake(argv, **kw):
            self.assertEqual(argv, ["ssh", "-T", "-F", *cli_profile, "exec",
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
                       "sys.stdout.write('X' * " + str(300000 if out and flood else 0) + ")\n"
                       "sys.exit(" + str(code) + ")\n")
            return actual([sys.executable,"-IBc",program], **kw)
        capture = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            with patch.object(message.subprocess, "Popen", side_effect=fake) as process, contextlib.redirect_stdout(capture):
                result = message.send(fields or request, cli_profile)
            process.assert_called_once()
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

    def test_explicit_policy_and_access_outcomes_precede_retry_advice(self):
        for refusal in ("This action was rejected due to unacceptable risk.",
                        "not authorised", "action not permitted", "permission required",
                        "blocked by policy", "approval required", "authentication required",
                        "approval refused", "access not allowed", "запрещено политикой",
                        "Approval request rejected by user", "User rejected the request"):
            for hint in ("request timed out", "HTTP 500", "Retry-After: 30",
                         "connection refused", "remote thread already has an active turn"):
                e = (refusal + "\n" + hint).encode()
                out = json.dumps({"type": "turn.failed", "error": {"message": refusal}}).encode()
                self.assertEqual(message.outcome(uid(1), b"", e, 1), "denied", refusal)
                self.assertEqual(message.outcome(uid(1), out, hint.encode(), 1), "denied", refusal)

    def test_only_explicit_http_status_500_is_transient(self):
        for field in ("status", "status_code"):
            for code in (500, "500"):
                out = json.dumps({"type": "error", "error": {field: code}}).encode()
                self.assertEqual(message.outcome(uid(1), out, b"", 1), "unknown")
                self.assertEqual(message.outcome(uid(1), out, b"approval required", 1), "denied")
        for field in ("message", "code"):
            out = json.dumps({"type": "error", field: 500}).encode()
            self.assertEqual(message.outcome(uid(1), out, b"", 1), "stopped")

    def test_specific_temporary_errors_keep_the_retry_policy(self):
        for message in ("HTTP 500 Internal Server Error", "HTTP/2 500", "request timed out",
                        "request timeout", "socket timeout", "read ETIMEDOUT"):
            self.assertEqual(self.run_cli("",message,1), "unknown")
            self.assertEqual(self.run_cli("",message+"; permission denied",1), "denied")
        self.assertEqual(self.run_cli("", "approval timed out",1), "stopped timeout")
        self.assertEqual(self.run_cli("", "usage limit reached, budget 500",1), "stopped quota")
        self.assertEqual(self.run_cli("", "unclassified 500 retries",1), "stopped")
        self.assertEqual(self.run_cli("", "HTTP 500\nRetry-After: 65",1), "unknown 65")

    def test_stops_use_a_finite_reason_without_echoing_user_or_transport_data(self):
        for error, code, reason in [
            ("ssh: Could not resolve hostname example.invalid", 255, "dns"),
            ("client ended", 255, "transport"),
            ("Error: deadline exceeded", 1, "timeout"),
            ("HTTP 409 Conflict", 1, "conflict"),
            ("Error: account usage limit reached", 1, "quota"),
            ("Error: target thread was not found", 1, "target"),
            ("Error: internal server error", 1, "server"),
            ("Error: invalid params -32602", 1, "request"),
            ("Error: turn submission failed", 1, "start"),
            ("Error: websocket handshake failed", 1, "handshake"),
            ("Error: failed to resume thread", 1, "resume"),
            ("Error: remote helper not present", 127, "command"),
        ]:
            with self.subTest(reason=reason):
                self.assertEqual(self.run_cli("",error + " /private-example/user\n",code), "stopped " + reason)
        self.assertEqual(self.run_cli("", "HTTP 409 Conflict and access denied", 1), "denied")
        self.assertEqual(self.run_cli("", "HTTP 409 Conflict\nRetry-After: 45", 1), "unknown 45")
        self.assertEqual(self.run_cli("", "no details to display", 1), "stopped")
        self.assertEqual(self.run_cli('{"type":"error","message":"thread was not found"}\n',"",1), "stopped target")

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
                        message.send(dict(request, **{k:val}),profile)
            for t in ("", "a\nb","/stop","x"*501,"https://example.org/","[ref]", "x\tz", "x\u202ey"):
                with self.assertRaises(ValueError): message.send(dict(request,text=t),profile)
            with self.assertRaises(ValueError): message.send(dict(request,args=["--last"]),profile)
            proc.assert_not_called()

    def test_conversation_sends_unchanged_text_and_no_internal_references(self):
        note = dict(thread=uid(1), text="Автор. Нужен разговор о переносе. Когда удобно?")
        self.assertEqual(message.format_message(note), note["text"])
        self.assertEqual(self.run_cli(start+turn, fields=note), "accepted")
        for key in ("card", "source", "space"):
            with self.assertRaises(ValueError):
                message.format_message({**note,key:uid(7)})


    def test_truncated_header_is_retryable_until_another_uuid_is_known(self):
        for cut in range(1,len(start)):
            with self.subTest(cut=cut):
                self.assertEqual(self.run_cli(start[:cut],"Connection reset by peer\n",255),"disconnected")
        self.assertEqual(self.run_cli(start[:46],"",1),"unknown")
        self.assertEqual(self.run_cli(start.replace(uid(1),uid(9)),"Connection reset\n",255),"wrong-target")

    def test_stdout_errors_are_not_returned_or_retried_after_an_explicit_denial(self):
        for data in [
            dict(type="error",message="403 Forbidden"),
            dict(type="error",message="permission denied"),
            dict(type="turn.failed",error=dict(message="401 Unauthorized")),
            dict(type="error",error=dict(status=403))]:
            for prefix in ["",start]:
                with self.subTest(variant=data["type"]):
                    self.assertEqual(self.run_cli(prefix+json.dumps(data)+"\n","",1),"denied")
        self.assertEqual(self.run_cli('{"type":"error","message":"403 Forbidden"}',"",1),"denied")

    def test_native_minimum_is_communicated_without_other_output(self):
        busy="Error: remote thread already has an active turn\n"
        self.assertEqual(self.run_cli("","Retry-After: 35\n"+busy,1),"busy 35")
        self.assertEqual(self.run_cli("","retry-after: 35\r\nRetry-After: 20\n"+busy,1),"busy 35")
        self.assertEqual(self.run_cli("","429 Too Many Requests\nRetry-After: 120\n",1),"unknown 120")
        self.assertEqual(self.run_cli(start[:43],"Retry-After: 65\nConnection reset\n",255),"disconnected 65")
        self.assertEqual(self.run_cli('{"type":"error","message":"429 Retry-After: 74"}\n',"",1),"unknown 74")
        self.assertEqual(self.run_cli("","403 Forbidden\nRetry-After: 75\n"+busy,1),"denied")
        self.assertEqual(self.run_cli(start+turn+'{"type":"error","message":"403 Forbidden"}\n'),"accepted")

    def test_delays_are_not_http_error_codes_and_dates_are_rounded_up(self):
        busy = "Error: remote thread already has an active turn\n"
        self.assertEqual(self.run_cli("", "Retry-After: 403\n" + busy, 1), "busy 403")
        with patch("time.time",return_value=0.2):
            self.assertEqual(message.retry_minimum("Retry-After: Thu, 01 Jan 1970 00:00:35 GMT"), 35)
        self.assertEqual(message.retry_minimum("retry after 9.1 seconds"), 10)
        self.assertEqual(message.retry_minimum("unrelated log 2026-01-01"),0)
        self.assertEqual(message.retry_minimum("Retry-After: 8, retry-after:45.1"),46)

    def test_completed_events_at_eof_and_field_order(self):
        reset="Connection reset by peer\n"
        header=json.dumps({"thread_id":uid(1),"type":"thread.started"})
        for one in [start.rstrip(),header, "  "+header+"  "]:
            for tail in [turn.strip(), " "+turn.strip()+" \r\n", '{"extra":1, "type":"turn.started"}']:
                data=one+"\r\n"+tail
                self.assertEqual(self.run_cli(data,reset,255,flood=False),"accepted")
                self.assertEqual(message.outcome(uid(1),data.encode(),reset.encode(),255),"accepted")
        for end in [turn[:-2],turn.rstrip()+"x",'{"type":"turn.started","type":"turn.failed"}']:
            self.assertEqual(self.run_cli(start+end,reset,255,flood=False),"disconnected")
        self.assertEqual(self.run_cli(header.replace(uid(1),uid(5))+"\n"+turn,reset,255,flood=False),
                         "wrong-target")
        self.assertEqual(self.run_cli(start+json.dumps({"thread_id":uid(5),"type":"turn.started"}),
                                      reset,255,flood=False),"wrong-target")

    def test_splits_at_every_byte_of_the_native_header(self):
        data=(start+turn).encode()
        for cut in range(len(data)+1):
            out=data[:cut]
            self.assertEqual(message.outcome(uid(1),out,b"Connection reset by peer",255),
                             "accepted" if cut>=len(data)-1 else "disconnected",cut)
        self.assertEqual(message.outcome(uid(1),data+b"x"*20000,b"",0),"accepted")

    def test_closed_foreign_destination_fences_retries_even_in_a_torn_record(self):
        target,other=uid(1),uid(8)
        reset="Connection reset by peer"
        variants=['{"type":"thread.started","thread_id":"'+other+'"',
                  '{"thread_id": "'+other+'", "type":"thread.started"',
                  ' { "extra":{"thread_id":"'+target+'"} , "thread_id" : "'+other+'"',
                  start+'{"type":"turn.started","thread_id":"'+other+'"']
        for bare in variants:
            close=bare.index(other)+len(other)+1
            for length in range(len(bare)+1):
                out=bare[:length].encode()
                expect="wrong-target" if length>=close else "disconnected"
                self.assertEqual(message.outcome(target,out,reset.encode(),255),expect,length)
            for suffix in ["", " ", ',"extra":', "}", "}\r\n"]:
                self.assertEqual(self.run_cli(bare+suffix,reset,255,flood=False),"wrong-target")
        for out in ['{"nested":{"thread_id":"'+other+'"}',
                    json.dumps({"message":"thread_id:"+other}),
                    '{"type":"thread.started","thread_id":"'+other+'-more"',
                    start+turn+json.dumps({"thread_id":other})]:
            self.assertNotEqual(message.outcome(target,out.encode(),reset.encode(),255),"wrong-target")

    def test_service_connection_loss_retries_but_never_overrides_a_policy_error(self):
        for reason in ("Connection refused (os error 111)", "connect ECONNREFUSED",
                       "Connection was refused", "broken pipe"):
            event = json.dumps({"type":"error","message":reason})
            self.assertEqual(self.run_cli(event, "", 1, flood=False), "disconnected")
        for veto in ("operation not permitted", "access refused", "approval rejected", "permission denied",
                     "403 Forbidden", "EPERM", "EACCES", "not authorized"):
            self.assertEqual(self.run_cli("", "Connection refused; " + veto, 255), "denied")

    def test_reject_duplicate_keys(self):
        with self.assertRaises(ValueError):
            message.parse(json.dumps(request)[:-1] + ',"thread":"' + uid(1) + '"}')

if __name__ == "__main__":
    unittest.main()
