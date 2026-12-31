"""Unprivileged container console. No Docker API, host fds or client environment."""
import json
import os
import pty
import select
import signal
import socket
import struct
import subprocess
import stat
import tempfile
import termios
import threading

BIN = "/usr/local/bin/codex"
PROFILE = "/home/codex/operator"
slots = threading.BoundedSemaphore(4)


def send(conn, kind, body):
    conn.sendall(kind + struct.pack("!I", len(body)) + body)


def read_exact(conn, size):
    data = bytearray()
    while len(data) < size:
        part = conn.recv(size - len(data))
        if not part:
            raise EOFError()
        data.extend(part)
    return bytes(data)


def serve(conn):
    proc = master = slave = None
    try:
        with conn, tempfile.TemporaryDirectory() as home:
            conn.settimeout(5)
            _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != 1002:
                return
            size, rows, cols = struct.unpack("!IHH", read_exact(conn, 8))
            if size > 131072 or bool(rows) != bool(cols):
                return
            args = json.loads(read_exact(conn, size))
            if type(args) is not list or any(type(a) is not str or "\0" in a for a in args):
                return
            conn.settimeout(None)
            env = dict(os.environ, HOME="/home/codex", CODEX_HOME=PROFILE)
            if rows:
                master, slave = pty.openpty()
                termios.tcsetwinsize(slave, (rows, cols))
            command = ["/usr/local/bin/python3", "-IB", "/opt/tty_exec.py"] if rows else [BIN]
            proc = subprocess.Popen([*command, *args], env=env, cwd=home, start_new_session=True,
                                    stdin=slave or -1, stdout=slave or -1, stderr=slave or -1)
            if slave is not None:
                os.close(slave)
                slave = None
            outputs = {master: b"o"} if rows else {proc.stdout.fileno(): b"o", proc.stderr.fileno(): b"e"}
            while outputs or proc.poll() is None:
                for fd in select.select([conn, *outputs], [], [], 0.25)[0]:
                    if fd is conn:
                        k, n = struct.unpack("!cI", read_exact(conn, 5))
                        if n > 65536:
                            return
                        data = read_exact(conn, n)
                        if k == b"f" and not rows:
                            proc.stdin.close()
                        elif k == b"w" and rows and n == 4:
                            termios.tcsetwinsize(master, struct.unpack("!HH", data))
                        elif k == b"c" and n == 0:
                            os.killpg(proc.pid, signal.SIGINT)
                        elif k == b"i":
                            while data:
                                data = data[os.write(master or proc.stdin.fileno(), data):]
                        else:
                            return
                    else:
                        try:
                            chunk = os.read(fd, 32768)
                        except OSError:
                            chunk = b""
                        if chunk:
                            send(conn, outputs[fd], chunk)
                        else:
                            del outputs[fd]
            send(conn, b"x", bytes([proc.wait() & 255]))
    except (ValueError, OSError, EOFError, RecursionError):
        pass
    finally:
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        for fd in (master, slave):
            if fd is not None:
                os.close(fd)
        slots.release()


if __name__ == "__main__":
    if os.getresuid() != (1002,)*3 or os.getresgid() != (1003,)*3 or os.getgroups():
        raise SystemExit(126)
    if os.path.lexists("/home/codex/.codex/auth.json") or os.path.exists("/work"):
        raise SystemExit(126)
    profile = os.lstat(PROFILE)
    if (not stat.S_ISDIR(profile.st_mode) or profile.st_uid != 1002
            or stat.S_IMODE(profile.st_mode) != 0o700):
        raise SystemExit(126)
    listener = socket.socket(fileno=int(os.environ.pop("LISTENER_FD")))
    while True:
        slots.acquire()
        peer, _ = listener.accept()
        threading.Thread(target=serve, args=(peer,), daemon=True).start()
