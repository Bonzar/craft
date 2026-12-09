"""Focused checks for the dedicated external App Server connection."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from ..mcp_server import ServiceConfig
from ..turn_source.external_transport import UnixWebSocketTransport


class ExternalAppServerTest(unittest.TestCase):
    def test_configuration_requires_source_roles_and_two_absolute_paths(self):
        basic = dict(db='/state/memory.sqlite3', provider='codex', model='gpt-6.2-sol')
        external = dict(capture_app_server_socket='/run/codex/control.sock',
                        capture_app_server_workdir='/run/app-server/job')
        with self.assertRaisesRegex(ValueError, 'External App Server requires'):
            ServiceConfig(**basic, **external)
        with self.assertRaisesRegex(ValueError, 'External App Server requires'):
            ServiceConfig(**basic, capture_app_server_roles=True,
                          capture_app_server_socket='/run/codex/control.sock')
        config = ServiceConfig(**basic, **external, capture_app_server_roles=True)
        self.assertEqual(config.capture_app_server_socket, external['capture_app_server_socket'])

    def test_unset_turn_deadline_waits_but_remains_cancellable(self):
        for limit in (None, 120):
            with self.subTest(limit=limit):
                wire = UnixWebSocketTransport.__new__(UnixWebSocketTransport)
                wire._initialize_rpc(lambda: False)
                wire.turn_timeout = limit
                with patch('prototypes.assertion_memory.turn_source.external_transport.time.monotonic',
                           side_effect=[0, 121, 601, 100000]):
                    wire.begin_turn()
                    if limit is None:
                        for _ in range(3):
                            self.assertIsNone(wire._remaining())
                    else:
                        with self.assertRaises(TimeoutError):
                            wire._remaining()
                wire.cancelled = lambda: True
                with self.assertRaisesRegex(RuntimeError, 'Generation cancelled'):
                    wire._remaining()

    def test_source_generator_can_use_only_the_base_owned_tools(self):
        from ..turn_source.external_cycle import session_instructions

        writer = session_instructions('generator')
        self.assertIn('frozen_capture', writer)
        self.assertIn('frozen_validate', writer)
        self.assertIn('Use no other tools', writer)
        self.assertNotIn('Do not perform repository, memory, or tool workflows.', writer)
        self.assertIn('Do not perform repository, memory, or tool workflows.',
                      session_instructions('reviewer'))

    def test_private_socket_uses_native_text_rpc_and_rejects_public_mode(self):
        from websockets.sync.server import unix_serve

        def reply(conn):
            request = json.loads(conn.recv(timeout=2))
            conn.send(json.dumps({'id': request['id'], 'result': {'ready': True}}))

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve(strict=True)
            path = root/'socket'
            with unix_serve(reply, path=str(path)) as server:
                t = Thread(target=server.serve_forever)
                t.start()
                try:
                    path.chmod(0o666)
                    with self.assertRaisesRegex(ValueError, 'private to Base'):
                        UnixWebSocketTransport(path, cancelled=lambda: False)
                    path.chmod(0o600)
                    wire = UnixWebSocketTransport(path, cancelled=lambda: False)
                    try:
                        wire.begin_turn()
                        self.assertEqual(wire.call('initialize', {}), {'ready': True})
                    finally:
                        wire.close()
                finally:
                    server.shutdown()
                    t.join(timeout=2)
