"""Loopback CONNECT for Codex. Never forward client headers or log request bytes."""
import base64
import http.client
import os
from pathlib import Path
import pwd
import re
import select
import socket
import socketserver
import threading
from urllib.parse import urlsplit, unquote_to_bytes

DESTINATIONS = frozenset(('chatgpt.com', 'codex-cloud-backend.chatgpt.com',
                          'auth.openai.com', 'api.openai.com'))
UPSTREAM = ('127.0.0.1', 18483)


def authorization(raw):
    url = urlsplit(raw.strip())
    if (url.scheme != 'http' or url.hostname != '127.0.0.1' or url.port != 18484
            or not url.username or not url.password or url.query or url.fragment):
        raise ValueError('Unexpected proxy configuration')
    value = unquote_to_bytes(url.username) + b':' + unquote_to_bytes(url.password)
    return 'Basic ' + base64.b64encode(value).decode('ascii')


def target(header):
    line = header.split(b'\r\n', 1)[0]
    m = re.fullmatch(rb'CONNECT ([a-z0-9.-]+):443 HTTP/1\.[01]', line)
    if m and m[1].decode() in DESTINATIONS:
        return m[1].decode()


def endpoint(address):
    return socket.inet_aton(address[0])[::-1].hex().upper() + ':%04X' % address[1]


def peer_owned(sock, uid):
    # Require the reverse tuple of this established TCP connection. A
    # different listener on the same port must never receive credentials.
    peer = endpoint(sock.getpeername())
    local = endpoint(sock.getsockname())
    with open('/proc/net/tcp') as entries:
        return any(f[1:4] == [peer, local, '01'] and int(f[7]) == uid
                   for f in (line.split() for line in entries))


class Connect(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.create_connection(UPSTREAM, timeout=10)
        if not peer_owned(self.sock, pwd.getpwnam('craft-vless').pw_uid):
            raise OSError('VLESS service unavailable')
        self._tunnel()


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        if not self.server.slots.acquire(False):
            return
        try:
            self.forward()
        except (OSError, http.client.HTTPException):
            pass
        finally:
            self.server.slots.release()

    def forward(self):
        client = self.request
        client.settimeout(10)
        request = b''
        while b'\r\n\r\n' not in request:
            part = client.recv(4096)
            if not part or len(request) + len(part) > 16384:
                return
            request += part
        host = target(request)
        if not host or not request.endswith(b'\r\n\r\n'):
            client.sendall(b'HTTP/1.1 403 Forbidden\r\n\r\n')
            return
        upstream = Connect(*UPSTREAM, timeout=10)
        try:
            upstream.set_tunnel(host, 443, headers={'Proxy-Authorization':self.server.auth})
            try:
                upstream.connect()
            except (OSError, http.client.HTTPException):
                client.sendall(b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
                return
            client.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
            sockets = [client, upstream.sock]
            while True:
                ready, _, _ = select.select(sockets, [], [], 300)
                if not ready:
                    return
                for source in ready:
                    chunk = source.recv(65536)
                    if not chunk:
                        return
                    sockets[1-sockets.index(source)].sendall(chunk)
        finally:
            upstream.close()


class Local(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    slots = threading.BoundedSemaphore(64)

    def handle_error(self, *unused):
        pass


if __name__ == '__main__':
    if not os.getuid():
        raise SystemExit(126)
    if (os.environ.get('LISTEN_PID') != str(os.getpid()) or
            os.environ.get('LISTEN_FDS') != '1'):
        raise SystemExit('Expected one systemd socket')
    path = Path(os.environ['CREDENTIALS_DIRECTORY']) / 'upstream'
    try:
        auth = authorization(path.read_text())
    except Exception:
        raise SystemExit('Upstream credential unavailable')
    address = ('127.0.0.1', 18485)
    with Local(address, Handler, bind_and_activate=False) as service:
        service.socket.close()
        service.socket = socket.socket(fileno=3)
        if (service.socket.getsockname() != address or
                not service.socket.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
            raise SystemExit('Unexpected listener')
        service.auth = auth
        service.serve_forever()
