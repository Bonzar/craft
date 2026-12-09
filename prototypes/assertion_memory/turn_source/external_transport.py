"""Native App Server client for a dedicated, permission-restricted Unix socket."""
import json
import os
from pathlib import Path
import stat
import time

from .transport import MAX_FRAME, RpcTransport


class UnixWebSocketTransport(RpcTransport):
    def __init__(self, path, *, cancelled, connect_timeout=5, turn_timeout=120):
        from websockets.sync.client import unix_connect

        endpoint = Path(path)
        if not endpoint.is_absolute() or endpoint.resolve(strict=True) != endpoint:
            raise ValueError('App Server socket must be an exact absolute path')
        parent = endpoint.parent.stat()
        info = endpoint.lstat()
        if (not stat.S_ISSOCK(info.st_mode) or not stat.S_ISDIR(parent.st_mode)
                or info.st_uid != os.geteuid()
                or parent.st_uid != info.st_uid or (info.st_mode | parent.st_mode) & 0o077):
            raise ValueError('App Server socket and its directory must be private to Base')
        if not (0 < connect_timeout <= 30) or (turn_timeout is not None and not 0 < turn_timeout <= 1800):
            raise ValueError('Invalid App Server deadline')
        self._initialize_rpc(cancelled)
        self.deadline = None
        self.process = None
        self.turn_timeout = turn_timeout
        self._socket = unix_connect(str(endpoint), uri='ws://localhost', open_timeout=connect_timeout,
                                    close_timeout=1, max_size=MAX_FRAME, max_queue=8,
                                    compression=None, proxy=None)

    def is_open(self):
        return not self.closed and self._socket.state.name == 'OPEN'

    def begin_turn(self):
        self.deadline = None if self.turn_timeout is None else time.monotonic() + self.turn_timeout

    def _remaining(self):
        if self.closed or self.cancelled():
            raise RuntimeError('Generation cancelled')
        if self.deadline is None:
            return None
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Turn deadline expired')
        return remaining

    def _send(self, message):
        self._remaining()
        text = json.dumps(message, ensure_ascii=False, separators=(',', ':'))
        if len(text.encode()) > MAX_FRAME:
            raise ValueError('App-server request exceeds frame limit')
        self._socket.send(text)

    def _receive(self):
        self.counter += 1
        while True:
            remaining = self._remaining()
            try:
                raw = self._socket.recv(timeout=.08 if remaining is None else min(.08, remaining))
            except TimeoutError:
                continue
            break
        if not isinstance(raw, str):
            raise ValueError('Expected a text frame from App Server')
        self.received_bytes += len(raw.encode())
        value = json.loads(raw)
        if not isinstance(value, dict) or value.get('jsonrpc', '2.0') != '2.0':
            raise ValueError('Invalid App Server JSON-RPC object')
        return value

    def close(self):
        if not self.closed:
            self.closed = True
            self._socket.close()
