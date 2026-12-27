import os
import runpy
import socket
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import proxy


class Failure(unittest.TestCase):
    def test_systemd_owner(self):
        check = runpy.run_path('codex')['trusted_listener']
        row = '0: 0100007F:4835 00000000:0000 0A 0 0 0 0'
        self.assertTrue(check([row], 18485))
        self.assertFalse(check([], 18485))
        self.assertFalse(check([row + '1002'], 18485))
        self.assertFalse(check([row, row], 18485))
        self.assertFalse(check([row.replace('0100007F','00000000')], 18485))

    def setUp(self):
        self.local = proxy.Local(('127.0.0.1',0), proxy.Handler)
        self.local.auth = 'Basic TEST_SENTINEL'
        thread = threading.Thread(target=self.local.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(self.local.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.local.shutdown)

    def test_upstream_failure(self):
        with socket.socket() as upstream:
            upstream.bind(('127.0.0.1',0))
            with patch.object(proxy,'UPSTREAM',upstream.getsockname()):
                with socket.create_connection(self.local.server_address,3) as client:
                    client.sendall(b'CONNECT chatgpt.com:443 HTTP/1.1\r\n\r\n')
                    self.assertEqual(client.recv(512),b'HTTP/1.1 502 Bad Gateway\r\n\r\n')

    def test_wrong_peer_receives_no_bytes(self):
        with socket.socket() as upstream:
            upstream.bind(('127.0.0.1',0))
            upstream.listen()
            upstream.settimeout(3)
            with patch.object(proxy,'UPSTREAM',upstream.getsockname()), \
                 patch.object(proxy.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=os.getuid()+1)):
                with socket.create_connection(self.local.server_address,3) as client:
                    client.sendall(b'CONNECT chatgpt.com:443 HTTP/1.1\r\n\r\n')
                    with upstream.accept()[0] as peer:
                        peer.settimeout(3)
                        self.assertEqual(client.recv(512),b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
                        self.assertEqual(peer.recv(512),b'')

    def test_disallowed_destination(self):
        with socket.create_connection(self.local.server_address,3) as client:
            client.sendall(b'CONNECT example.org:443 HTTP/1.1\r\n\r\n')
            self.assertEqual(client.recv(512),b'HTTP/1.1 403 Forbidden\r\n\r\n')
