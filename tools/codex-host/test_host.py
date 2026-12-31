import os
from types import SimpleNamespace
import runpy
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import proxy

cli = runpy.run_path(str(Path(__file__).with_name('codex')))


class Tests(unittest.TestCase):
    def test_missing_release(self):
        with patch.object(os, 'lstat', side_effect=FileNotFoundError), \
             patch.object(os, 'execve') as execute:
            with self.assertRaisesRegex(SystemExit, 'Managed Codex executable unavailable'):
                cli['main']()
            execute.assert_not_called()

    def test_home_scope(self):
        account = SimpleNamespace(pw_uid=1002, pw_gid=1003, pw_dir='/home/operator')
        for uid, original in [(0, {}), (1001, {}), (1002, {'CODEX_HOME': '/custom'})]:
            env = original.copy()
            with patch.object(os, 'getuid', return_value=uid):
                cli['select_home'](env, '/missing-selector', account)
            self.assertEqual(env, original)
        with patch.object(os, 'getuid', return_value=1002):
            self.assertRaises(SystemExit, cli['select_home'], {}, '/missing-selector', account)

    def test_environment(self):
        env = cli['environment']({'HOME':'/user','CODEX_HOME':'/custom',
                                  'No_Proxy':'*','HTTP_PROXY':'bad','PATH':'/bin'})
        self.assertNotIn('No_Proxy',env)
        self.assertEqual(env['NO_PROXY'],'')
        self.assertEqual(env['CODEX_HOME'],'/custom')
        self.assertEqual(env['HOME'],'/user')
        for k in ('HTTPS_PROXY','http_proxy','ALL_PROXY','all_proxy'):
            self.assertEqual(env[k],'http://127.0.0.1:18485')

    def test_fixed_destinations(self):
        self.assertEqual(proxy.target(b'CONNECT chatgpt.com:443 HTTP/1.1'),'chatgpt.com')
        for uri in [b'chatgpt.com.test:443', b'chatgpt.com:80', b'127.0.0.1:443',
                    b'chatgpt.com@evil.example:443']:
            self.assertIsNone(proxy.target(b'CONNECT '+uri+b' HTTP/1.1'))

    def test_config(self):
        self.assertEqual(proxy.authorization('http://u:p@127.0.0.1:18484'),'Basic dTpw')
        for bad in ('http://u:p@localhost:18484','http://127.0.0.1:18484'):
            self.assertRaises(ValueError,proxy.authorization,bad)

    def test_peer(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            sock.listen()
            with socket.create_connection(sock.getsockname(), 3) as client, sock.accept()[0]:
                self.assertTrue(proxy.peer_owned(client,os.getuid()))
                self.assertFalse(proxy.peer_owned(client,os.getuid()+1))

    def test_tcp_policy(self):
        with socket.socket() as ok, socket.socket() as blocked:
            for s in (ok, blocked):
                s.bind(('127.0.0.1',0))
                s.listen()
            proc = subprocess.run([sys.executable,'-IB','-c',"""
import runpy,socket,sys
runpy.run_path('codex')['network'](int(sys.argv[1]))
socket.create_connection(('127.0.0.1',int(sys.argv[1])),1).close()
try:
 socket.create_connection(('127.0.0.1',int(sys.argv[2])),1)
except PermissionError:
 sys.exit(0)
sys.exit(1)
""",str(ok.getsockname()[1]),str(blocked.getsockname()[1])],timeout=5)
            self.assertEqual(proc.returncode,0)

    def test_loopback(self):
        with socket.socket() as origin, proxy.Local(('127.0.0.1',0),proxy.Handler) as local:
            origin.bind(('127.0.0.1',0))
            origin.listen()
            origin.settimeout(3)
            local.auth='Basic dTpw'
            thread=threading.Thread(target=local.serve_forever,daemon=True)
            thread.start()
            try:
                with patch.object(proxy,'UPSTREAM',origin.getsockname()), \
                     patch.object(proxy.pwd,'getpwnam',return_value=type('User',(),{'pw_uid':os.getuid()})):
                    with socket.create_connection(local.server_address,3) as client:
                        client.sendall(b'CONNECT chatgpt.com:443 HTTP/1.1\r\nExtra: bad\r\n\r\n')
                        with origin.accept()[0] as peer:
                            peer.settimeout(3)
                            header=peer.recv(2048)
                            self.assertIn(b'Proxy-Authorization: Basic dTpw',header)
                            self.assertNotIn(b'Extra:',header)
                            peer.sendall(b'HTTP/1.1 200 OK\r\n\r\n')
                            reply=client.recv(1024)
                            self.assertIn(b'200',reply)
                            self.assertNotIn(b'dTpw',reply)
                            client.sendall(b'ping')
                            self.assertEqual(peer.recv(4),b'ping')
            finally:
                local.shutdown()
                thread.join()


if __name__ == '__main__':
    unittest.main()
