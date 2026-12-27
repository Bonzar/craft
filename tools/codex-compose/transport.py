"""Linux amd64, Landlock ABI 4+. No user-controlled destination or client command."""
import ctypes
import os
import select
import socket
import sys
import threading
from pathlib import Path

SOCK = '/link/xray.sock'
TARGET = ('127.0.0.1', int(os.environ.pop('XRAY_LOCAL_PORT')))
if not 1 <= TARGET[1] <= 65535 or os.geteuid() == 0:
    raise SystemExit(126)


def restrict_tcp():
    # Linux x86_64 UAPI. Deny all TCP binds, allow only one TCP destination port.
    libc = ctypes.CDLL(None, use_errno=True)
    pair = ctypes.c_uint64 * 2
    if libc.syscall(444, 0, 0, 1) < 4:
        raise SystemExit(126)
    rules = pair(0, 3)
    fd = libc.syscall(444, ctypes.byref(rules), ctypes.sizeof(rules), 0)
    if fd < 0:
        raise SystemExit(126)
    try:
        port = pair(2, TARGET[1])
        if libc.syscall(445, fd, 2, ctypes.byref(port), 0) != 0:
            raise SystemExit(126)
        if libc.syscall(446, fd, 0) != 0:
            raise SystemExit(126)
    finally:
        os.close(fd)


def limit(event, args):
    if event == 'socket.connect' and args[1] != TARGET:
        raise PermissionError()
    if event == 'socket.bind' and args[1] != SOCK:
        raise PermissionError()
    if event == 'socket.__new__' and (
        args[1] not in (socket.AF_UNIX, socket.AF_INET) or args[2] != socket.SOCK_STREAM
    ):
        raise PermissionError()


def relay(conn):
    with conn, socket.socket(socket.AF_INET, socket.SOCK_STREAM) as upstream:
        try:
            upstream.settimeout(12)
            conn.settimeout(12)
            upstream.connect(TARGET)
            pair = [conn, upstream]
            while ready := select.select(pair, [], [], 120)[0]:
                for src in ready:
                    data = src.recv(65536)
                    if not data:
                        return
                    pair[1 - pair.index(src)].sendall(data)
        except OSError:
            return


def main():
    restrict_tcp()
    sys.addaudithook(limit)
    os.umask(0o117)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        if Path(SOCK).is_socket():
            os.unlink(SOCK)
        listener.bind(SOCK)
        listener.listen(16)
        while True:
            client, _ = listener.accept()
            threading.Thread(target=relay, args=(client,), daemon=True).start()


if __name__ == '__main__':
    main()
