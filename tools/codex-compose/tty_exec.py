"""Run after setsid in a fresh interpreter, never a threaded preexec_fn."""
import fcntl
import os
import sys
import termios

if os.getuid() != 1002 or os.getgid() != 1003 or not os.isatty(0):
    sys.exit(126)
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
fd = os.open('/dev/tty', os.O_RDWR | os.O_CLOEXEC)
if os.tcgetpgrp(fd) != os.getpgrp():
    sys.exit(126)
os.close(fd)
binary = '/usr/local/bin/codex'
os.execv(binary, [binary, *sys.argv[1:]])
