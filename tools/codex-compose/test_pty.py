"""Linux terminal test. Only the UID check and final Codex target are simulated."""
import os
import pty
import select
import signal
import subprocess
import sys
import termios
import time
from pathlib import Path

fixture = r"""
import os, signal, sys, runpy, termios
from unittest.mock import patch
def target(executable, args):
    assert executable == '/usr/local/bin/codex'
    assert args[1:] == ['--help', 'two words', '; id']
    with open('/dev/tty', 'rb', buffering=0) as tty:
        assert os.tcgetpgrp(tty.fileno()) == os.getpgrp()
        print('tty-ok', *termios.tcgetwinsize(0), flush=True)
        signal.signal(signal.SIGWINCH, lambda *_: print('resize', *termios.tcgetwinsize(0), flush=True))
        signal.signal(signal.SIGINT, lambda *_: sys.exit(42))
        print('ready', flush=True)
        while True:
            signal.pause()
with patch.object(os,'getuid',return_value=1002), patch.object(os,'getgid',return_value=1003), patch.object(os,'execv',target):
    runpy.run_path(sys.argv.pop(1),run_name='__main__')
"""
def observe(master, wanted):
    buf = b''
    until = time.monotonic() + 4
    while wanted not in buf:
        if time.monotonic() > until or not select.select([master], [], [], 4)[0]:
            raise AssertionError("TTY timeout")
        try: buf += os.read(master, 4096)
        except OSError: raise AssertionError(buf)
    return buf

def check():
    master, slave = pty.openpty()
    termios.tcsetwinsize(slave,(31,97))
    args = [sys.executable, '-IB', '-c', fixture, str(Path(__file__).with_name("tty_exec.py")),
            '--help', 'two words', '; id']
    proc = subprocess.Popen(args, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
    os.close(slave)
    try:
        assert b'tty-ok 31 97' in observe(master, b'ready')
        termios.tcsetwinsize(master,(43,100))
        observe(master, b'resize 43 100')
        os.write(master, b'\x03')
        assert proc.wait(4) == 42
        print("PASS /dev/tty foreground group, argv, resize, SIGINT, close")
    finally:
        os.close(master)
        if proc.poll() is None:
            proc.kill()
            proc.wait()

if __name__ == '__main__':
    check()
