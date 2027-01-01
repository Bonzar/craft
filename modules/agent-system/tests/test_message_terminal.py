"""Full terminal path, with a synthetic transport on the local test PATH."""
import json
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import tempfile
import time
import unittest

from test_message import request, start, turn, message, profile


class Terminal(unittest.TestCase):
    def test_private_input_and_immediate_admission_while_the_cli_is_busy(self):
        # A private directory with just the fake executable guarantees that
        # even a broken test cannot use the host's SSH configuration.
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp, "ssh")
            fake.write_text(f"""#!{sys.executable} -IB
import os,sys
assert sys.argv[-2:] == [{request["thread"]!r}, "-"]
assert sys.stdin.buffer.read().decode() == {message.format_message(request)!r}
os.write(1, {start[:9].encode()!r})
os.write(1, {(start[9:]+turn).encode()!r})
assert open("release", "rb").read(1) == b"g"
os.write(1,b"private response"*10000)
os.write(2,b"private diagnostic"*10000)
""", encoding="utf8")
            fake.chmod(0o700)
            parent, child = pty.openpty()
            # The transport gets only stdin/stdout/stderr. Use a FIFO as a
            # test-only rendezvous to keep the fake CLI alive after start.
            os.mkfifo(Path(tmp, "release"))
            unblock = os.open(Path(tmp, "release"),os.O_RDWR | os.O_NONBLOCK)
            env = {"PATH":tmp, "HOME":tmp, "LC_ALL":"C.UTF-8"}
            try:
                with subprocess.Popen([sys.executable, "-IB", str(Path(message.__file__).resolve()), *profile],
                                      cwd=tmp, env=env, stdin=child, stdout=child, stderr=child,
                                      start_new_session=True) as proc:
                    def receive(token):
                        data=b""
                        end=time.monotonic()+5
                        while token not in data.replace(b"\r",b""):
                            self.assertTrue(select.select([parent],[],[],max(0,end-time.monotonic()))[0], repr(data[:92]))
                            data+=os.read(parent,4096)
                        return data.decode().replace("\r","")
                    try:
                        self.assertEqual(receive("Сообщение в рабочий чат: ".encode()),"Сообщение в рабочий чат: ")
                        os.write(parent,(json.dumps(request,ensure_ascii=False)+"\n").encode())
                        self.assertEqual(receive(b"accepted\n").strip(),"accepted")
                        self.assertIsNone(proc.poll())
                        os.write(unblock,b"g")
                        self.assertEqual(proc.wait(timeout=4),0)
                        self.assertEqual(select.select([parent],[],[],0)[0],[])
                        self.assertEqual(sorted(os.listdir(tmp)),["release","ssh"])
                    finally:
                        if proc.poll() is None:
                            os.write(unblock,b"g")
                            proc.kill()
            finally:
                for fd in (unblock,parent,child):
                    os.close(fd)


if __name__ == "__main__":
    unittest.main()
