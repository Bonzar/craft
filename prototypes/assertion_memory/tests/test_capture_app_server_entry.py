import asyncio
import json
import socket
from dataclasses import asdict, replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from httpx import AsyncClient
import uvicorn

from ..http_server import create_http_app
from ..mcp_server import ServiceConfig, _eligible_processing_work, main


class CaptureAppServerEntrypoints(IsolatedAsyncioTestCase):
    def setUp(self):
        work = self.enterContext(TemporaryDirectory())
        self.db = str(Path(work) / 'capture.sqlite3')
        self.config = ServiceConfig(db=self.db, provider='codex', model='gpt-6.2-sol',
                                    processing_session_ids=('allowed',))
        self.opt_in = replace(self.config, capture_app_server_session='allowed')
        self.token = 'synthetic-' + 'x' * 32

    async def submit(self, config):
        listener = self.enterContext(socket.socket())
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        host = f'127.0.0.1:{port}'
        app = create_http_app(config, self.token, host, port=port)
        server = uvicorn.Server(uvicorn.Config(app, log_level='critical', access_log=False))
        task = asyncio.create_task(server.serve(sockets=[listener]))

        async def stop():
            server.should_exit = True
            await asyncio.wait_for(task, 5)

        self.addAsyncCleanup(stop)
        async with asyncio.timeout(5):
            while not server.started:
                await asyncio.sleep(.01)

        async with AsyncClient(base_url='http://' + host, trust_env=False) as client:
            for session in ('allowed', 'other'):
                response = await client.post('/mcp', headers={
                    'Authorization': 'Bearer ' + self.token,
                    'Accept': 'application/json, text/event-stream',
                }, json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
                    'name': 'memory_capture_message', 'arguments': {
                        'session_id': session, 'message_id': session, 'actor_id': 'fixture',
                        'role': 'user', 'position': 0, 'scope': 'workshop',
                        'source': 'fixture://entry', 'text': 'The gate opens at nine.',
                    }}})
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()['result'].get('isError'))

    async def test_default_keeps_ordinary_capture(self):
        with patch('prototypes.assertion_memory.mcp_server.WorkerLauncher.start'), patch(
            'prototypes.assertion_memory.capture_app_server_entry.configured_capture_cycle'
        ) as factory:
            await self.submit(self.config)
            factory.assert_not_called()
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT DISTINCT phase FROM memory_capture_jobs').fetchall(),
                             [('extract',)])

    async def test_http_and_cli_worker_share_one_source_admission(self):
        def factory(_):
            self.fail('test must not start a model')

        with patch('prototypes.assertion_memory.mcp_server.WorkerLauncher.start'), patch(
            'prototypes.assertion_memory.capture_app_server_entry.configured_capture_cycle',
            return_value=factory,
        ) as configured:
            await self.submit(self.opt_in)
            self.assertTrue(_eligible_processing_work(self.opt_in))
            with patch('prototypes.assertion_memory.query_jobs.drain_capture_queries') as drain:
                self.assertEqual(await asyncio.to_thread(main, ['--worker-config-json', json.dumps(asdict(self.opt_in)),
                                       '--worker-limit', '1']), 0)
                drain.assert_awaited_once_with(ServiceConfig(**json.loads(json.dumps(asdict(self.opt_in)))),
                                               'allowed', 1, capture_query_cycle=factory)
            self.assertEqual(configured.call_count, 2)
        with sqlite3.connect(self.db) as db:
            rows = db.execute(
                'SELECT e.session_id,e.scope,e.source,e.prompt,j.phase FROM memory_raw_events e '
                'JOIN memory_capture_jobs j ON e.id=j.event_id ORDER BY e.session_id').fetchall()
        self.assertEqual(rows, [
            ('allowed', 'workshop', 'fixture://entry', 'The gate opens at nine.', 'capture_query'),
            ('other', 'workshop', 'fixture://entry', 'The gate opens at nine.', 'extract'),
        ])

    def test_unavailable_factory_refuses_both_entrypoints_before_db_open(self):
        with patch.dict('os.environ', {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'requires ASSERTION_CAPTURE_APP_SERVER_BIN'):
                create_http_app(self.opt_in, self.token, '127.0.0.1:8793')
            with self.assertRaises(SystemExit) as stopped:
                main(['--worker-config-json', json.dumps(asdict(self.opt_in))])
        self.assertEqual(stopped.exception.code, 1)
        self.assertFalse(Path(self.db).exists())
