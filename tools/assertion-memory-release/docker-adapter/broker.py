"""Fixed, local, UID-bound ingress for an already configured receiver."""
import json
import os
from pathlib import Path
import socket
import socketserver
import stat
import struct

MAX_REPLY = 4096
COMMAND_DENIED = {"status": "rejected", "error": "command_denied"}


def serve_visual(stream, *, receiver, lane, signers, deploy, verify, pattern, state):
    header = stream.readline(257)
    if not header.endswith(b"\n") or len(header) > 256:
        raise ValueError("command_denied")
    command = header[:-1].decode("ascii")
    return receiver(lane, command, stream, verify=verify, deploy=deploy,
                    command_pattern=pattern, signers=signers, state=state)


class Broker(socketserver.UnixStreamServer):
    """One endpoint, one configured handler. The request cannot select either."""

    def __init__(self, path, uid, gid, receiver):
        path = Path(path)
        parent = path.parent
        info = parent.stat()
        if (os.geteuid() != 0 or uid <= 0 or parent.resolve(strict=True) != parent
                or info.st_uid != 0 or info.st_mode & 0o022 or os.path.lexists(path)):
            raise ValueError("untrusted endpoint")
        self.path, self.uid, self.receiver = path, uid, receiver
        super().__init__(str(path), Request)
        os.chown(path, 0, gid)
        os.chmod(path, 0o660)

    def server_close(self):
        super().server_close()
        if self.path.exists() and stat.S_ISSOCK(self.path.lstat().st_mode):
            self.path.unlink()


class Request(socketserver.StreamRequestHandler):
    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def handle(self):
        _, uid, _ = struct.unpack("3i", self.request.getsockopt(socket.SOL_SOCKET,
                                        socket.SO_PEERCRED, struct.calcsize("3i")))
        reply = COMMAND_DENIED
        if uid == self.server.uid:
            try:
                reply = self.server.receiver(self.rfile)
            except Exception:
                reply = {"status": "rejected", "error": "receiver_denied"}
        result = json.dumps(reply, separators=(",", ":")).encode() + b"\n"
        if len(result) <= MAX_REPLY:
            self.wfile.write(result)

    def finish(self):
        try:
            super().finish()
        except (BrokenPipeError, ConnectionResetError):
            pass


def exchange(path, chunks, *, expected_uid=0):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(55)
        conn.connect(str(path))
        _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET,
                                        socket.SO_PEERCRED, struct.calcsize("3i")))
        if uid != expected_uid:
            raise ValueError("unexpected broker identity")
        for chunk in chunks:
            conn.sendall(chunk)
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile("rb") as reply:
            raw = reply.read(MAX_REPLY + 1)
        if not raw.endswith(b"\n") or len(raw) > MAX_REPLY:
            raise ValueError("invalid broker receipt")
        return json.loads(raw)


def chunks(stream):
    while data := stream.read(64 * 1024):
        yield data
