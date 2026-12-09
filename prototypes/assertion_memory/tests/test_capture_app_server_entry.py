from contextlib import contextmanager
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

    def assert_verified_assertion(self, research, identity, text):
        self.assertIsNotNone(research.assertion)
        candidate, _, raw_proofs = research.assertion
        self.assertEqual(candidate['text'], text)
        self.assertEqual(research.question, text, 'preserve the assertion, do not turn it into a question')
        self.assertEqual(research.records[0]['role'], 'verified_assertion')
        self.assertTrue(raw_proofs)
        self.assertTrue(all(basis['event_id'] == identity and basis.get('span') for basis in raw_proofs))
        self.assertFalse(research.selection.capture_reads_closed)
        self.assertFalse(research.engine.store._writing)

    async def test_source_roles_follow_ordinary_capture_across_sessions(self):
        from ..storage import MemoryStore
        from ..thought_processing import TracedThoughtWorker
        config = replace(self.config, processing_session_ids=None, capture_app_server_roles=True)
        calls = []
        self_outer = self

        @contextmanager
        def open_cycle(event_id):
            class Cycle:
                def construct(self, envelope):
                    calls.append(('construct', event_id))
                    return {'thoughts': [{'text': 'The gate opens at nine.', 'question': None,
                                          'support_fragments': [0]}], 'needs_detail': None}

                def verify(self, envelope, offered, *, question=None, allow_non_durable=False):
                    calls.append(('verify', event_id))
                    return ()

                def research(self, snapshot):
                    self_outer.assert_verified_assertion(snapshot, event_id, 'The gate opens at nine.')
                    calls.append(('research', event_id))
                    return {'thoughts': [], 'needs_detail': None}, snapshot.envelope()

            yield Cycle()

        with patch('prototypes.assertion_memory.mcp_server.WorkerLauncher.start'), patch(
                'prototypes.assertion_memory.capture_app_server_entry.configured_capture_cycle',
                return_value=open_cycle):
            await self.submit(config)
        with MemoryStore(self.db) as store:
            service = config.service(store)
            worker = TracedThoughtWorker(service.queue, service.engine, lane='source', capture_cycle=open_cycle)
            with store.transaction() as db:
                ids = [row[0] for row in db.execute('SELECT id FROM memory_raw_events ORDER BY rowid')]
            for event_id in ids:
                result = worker.run_once()
                self.assertEqual(result.status, 'completed', result.error)
            self.assertEqual(calls, [(role, event) for event in ids for role in ('construct', 'verify', 'research')])
            self.assertIsNone(worker.run_once())
            maintenance = TracedThoughtWorker(service.queue, service.engine, lane='maintenance')
            with patch.object(maintenance, '_consolidate', return_value={'status': 'completed'}) as handler:
                maintenance.run_once()
                handler.assert_called_once()

    async def test_source_roles_maintenance_questions_follow_the_final_stored_thought(self):
        from ..query_jobs import QueryJobs
        from ..storage import MemoryStore
        from ..thought_processing import TracedThoughtWorker

        config = replace(self.config, processing_session_ids=None, capture_app_server_roles=True)
        text = 'The gate opens at nine.'
        questions = ['Which gate opens at nine?', 'When does the gate open?']
        events, answers, assertions = [], [], []

        @contextmanager
        def open_cycle(identity):
            class Cycle:
                def construct(self, envelope):
                    return {'thoughts': [{'text': text, 'question': None,
                                          'support_fragments': [0]}], 'needs_detail': None}

                def verify(self, envelope, offered, *, question=None, allow_non_durable=False):
                    return ()

                def research(self, snapshot):
                    self_outer.assert_verified_assertion(snapshot, identity, text)
                    assertions.append(identity)
                    return {'thoughts': [], 'needs_detail': None}, snapshot.envelope()

                def followup_questions(self, thoughts):
                    self_outer.assertEqual(tuple(thoughts), (text,))
                    events.append(identity)
                    return [{'slot': 0, 'questions': [
                        {'question': q, 'basis': 'gate'} for q in questions]}]

            yield Cycle()

        self_outer = self

        def answer(cfg, *, capture_bound, capture_query_cycle, **arguments):
            self.assertEqual(cfg, config)
            self.assertTrue(capture_bound)
            self.assertIs(capture_query_cycle, open_cycle)
            answers.append(arguments)
            return {'answer_accepted': True}

        with patch('prototypes.assertion_memory.mcp_server.WorkerLauncher.start'), patch(
                'prototypes.assertion_memory.capture_app_server_entry.configured_capture_cycle',
                return_value=open_cycle):
            await self.submit(config)

        def drain():
            with MemoryStore(self.db) as store:
                service = config.service(store)
                source = TracedThoughtWorker(service.queue, service.engine, lane='source',
                                             capture_cycle=open_cycle)
                completed = source.run_once()
                self.assertEqual(completed.status, 'completed', completed.error)
                event = service.queue.get_event(completed.event_id)
                worker = TracedThoughtWorker(service.queue, service.engine, lane='maintenance',
                                             followup_cycle=open_cycle, followup_config=config)
                result = worker.run_once()
                self.assertEqual(result['status'], 'completed', result.get('error'))
                self.assertEqual(len(completed.extracted_ids), 1)
                return event, service.thoughts.get(completed.extracted_ids[0])

        regular_answers = []
        def dispatch(**kwargs):
            if kwargs.get('source_event_id') is not None:
                return answer(config, capture_bound=True, capture_query_cycle=open_cycle, **kwargs)
            regular_answers.append(kwargs)
            return {'answer_accepted': True}
        owner = QueryJobs(self.db, dispatch, lambda **_: None)
        async with owner.lifespan():
            # The live HTTP service already holds the only interactive flock.
            # Source maintenance must still finish and add jobs to that same table.
            event, origin = await asyncio.to_thread(drain)
            await owner(query='A direct user question')
            with self.assertRaises(ValueError):
                await owner(query='Forged origin?', source_event_id=event.id)
            for _ in range(100):
                with sqlite3.connect(self.db) as db:
                    settled = db.execute(
                        "SELECT count(*) FROM memory_interactive_queries "
                        "WHERE request_key GLOB 'capture-thought-*' AND state='completed'").fetchone()[0]
                if settled == len(questions):
                    break
                await asyncio.sleep(.03)
        self.assertEqual(settled, len(questions))
        self.assertEqual(regular_answers, [{'query': 'A direct user question'}])
        self.assertEqual(events, [event.id])
        self.assertEqual(assertions, [event.id])
        self.assertEqual(answers, [dict(query=q, scope=event.scope,
                                       request_session_id=event.session_id,
                                       recorded_as_of=event.recorded_at, source_event_id=event.id,
                                       source_thought=[origin.id, origin.version]) for q in questions])
        with sqlite3.connect(self.db) as db:
            rows = db.execute("SELECT request_key,state FROM memory_interactive_queries "
                              "WHERE request_key GLOB 'capture-thought-*'").fetchall()
        self.assertEqual(len(rows), len(questions))
        self.assertTrue(all(key.startswith('capture-thought-') and state == 'completed' for key, state in rows))

    def test_start_binds_the_reviewed_hook_in_each_release_without_manual_hashes(self):
        import hashlib
        import json
        import shlex
        import sys
        from contextlib import nullcontext
        from .. import frozen_craft_runner as runner
        from ..capture_app_server_entry import configured_capture_cycle
        from ..model import ModelError

        body = Path(runner.__file__).with_name('frozen_hook.py').read_bytes()
        work = Path(self.db).parent
        cfg = replace(self.config, processing_session_ids=None, capture_app_server_roles=True)
        env = dict(CODEX_HOME=str(work),
                   ASSERTION_CAPTURE_APP_SERVER_BIN=str(Path(sys.executable).resolve()),
                   ASSERTION_CAPTURE_APP_SERVER_CATALOG=str(Path(__file__).resolve()),
                   ASSERTION_CAPTURE_APP_SERVER_HOOK_KEY='stale-ignored',
                   ASSERTION_CAPTURE_APP_SERVER_HOOK_HASH='stale-ignored')
        hashes = []
        for version in ('release-one', 'release two'):
            package = work / version
            package.mkdir()
            module = package / 'frozen_craft_runner.py'
            module.touch()
            hook = package / 'frozen_hook.py'
            hook.write_bytes(body)
            with patch.dict('os.environ', env, clear=True), patch.object(
                    runner, '__file__', str(module)), patch.object(
                    runner, 'serve_cycle', return_value=nullcontext()) as start:
                factory = configured_capture_cycle(cfg)
                with factory('event'):
                    pass
                self.assertEqual(start.call_count, 2)
                trust = [call.kwargs['hook_trust'] for call in start.call_args_list]
                self.assertEqual(trust[0], trust[1])
                key, digest = trust[0]
                command, _ = runner.frozen_hook_options(trust[0])
                self.assertEqual(command, 'python3 ' + shlex.quote(str(hook)))
                self.assertEqual(key, '/<session-flags>/config.toml:pre_tool_use:0:0')
                normalized = ('{"event_name":"pre_tool_use","hooks":[{"async":false,"command":'
                              + json.dumps(command, ensure_ascii=False)
                              + ',"timeout":1,"type":"command"}],"matcher":"frozen_capture"}')
                self.assertEqual(digest, 'sha256:' + hashlib.sha256(normalized.encode()).hexdigest())
                hashes.append(digest)
                hook.write_bytes(body + b'\n# tampered\n')
                with self.assertRaisesRegex(ModelError, 'unexpected frozen hook program'):
                    with factory('event'):
                        self.fail('modified payload must not enter the provider')
                self.assertEqual(start.call_count, 2)
                hook.unlink()
                hook.symlink_to(Path(__file__).resolve())
                with self.assertRaisesRegex(ValueError, 'App Server capture preflight failed'):
                    configured_capture_cycle(cfg)
                self.assertEqual(start.call_count, 2)
        self.assertNotEqual(hashes[0], hashes[1])

    def test_native_failure_keeps_sanitized_first_cause(self):
        from ..capture_app_server_entry import configured_capture_cycle
        from ..turn_source.capture_repair import RepairProviderUncertain
        import sys

        config = replace(self.config, processing_session_ids=None, capture_app_server_roles=True)
        error = RepairProviderUncertain('private provider text')
        @contextmanager
        def failed_cycle(stats):
            stats['first_native_failure'] = {
                'role':'reviewer','operation':'verify','stage':'native_turn',
                'reason':'provider_turn_failed',
                'observation':{'terminal_status':'failed','terminal_category':'httpConnectionFailed:503',
                               'raw':'private provider text'},
                'counters':{('error','responseStreamDisconnected',None,True,'request_timeout'):2},
            }
            stats['tool_results'] = ['private tool result']
            if previous_fallback:
                stats['ws_to_https_observed'] = True  # from an earlier turn
            raise error
            yield

        def serve(_bin, _home, _cwd, stats, **_kwargs):
            return failed_cycle(stats)

        env = dict(CODEX_HOME=str(Path(self.db).parent),
                   ASSERTION_CAPTURE_APP_SERVER_BIN=str(Path(sys.executable).resolve()),
                   ASSERTION_CAPTURE_APP_SERVER_CATALOG=str(Path(__file__).resolve()),
                   ASSERTION_CAPTURE_APP_SERVER_HOOK_KEY='test', ASSERTION_CAPTURE_APP_SERVER_HOOK_HASH='test')
        with patch.dict('os.environ', env), patch(
                'prototypes.assertion_memory.frozen_craft_runner.serve_cycle', side_effect=serve):
            factory = configured_capture_cycle(config)
            for previous_fallback in (False, True):
                with self.subTest(previous_fallback=previous_fallback):
                    with self.assertLogs('prototypes.assertion_memory.capture_app_server_entry') as logs:
                        with self.assertRaises(RepairProviderUncertain) as stopped:
                            with factory('private event ID'):
                                self.fail('fixture must fail before yielding')
                    self.assertIs(stopped.exception, error)
                    record = logs.output[0]
                    payload = json.loads(record.split('Frozen capture failure: ',1)[1])
                    self.assertEqual((payload['role'],payload['operation']),('reviewer','verify'))
                    self.assertEqual(payload['reason'],'provider_turn_failed')
                    self.assertEqual(payload['terminal'],
                                     {'status':'failed','category':'httpConnectionFailed','http_status':503})
                    self.assertEqual(payload['thread_window_ws_to_https'],'unknown')
                    self.assertRegex(payload['attempt_id'],r'^[0-9a-f]{32}$')
                    self.assertNotIn('private', record)

    def test_unavailable_factory_refuses_both_entrypoints_before_db_open(self):
        with patch.dict('os.environ', {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'requires ASSERTION_CAPTURE_APP_SERVER_BIN'):
                create_http_app(self.opt_in, self.token, '127.0.0.1:8793')
            with self.assertRaises(SystemExit) as stopped:
                main(['--worker-config-json', json.dumps(asdict(self.opt_in))])
        self.assertEqual(stopped.exception.code, 1)
        self.assertFalse(Path(self.db).exists())
