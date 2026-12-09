import asyncio
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
from unittest import IsolatedAsyncioTestCase

from .query_jobs import QueryJobs, formulate_capture_question, formulate_capture_questions
from .storage import MemoryStore


class InteractiveQueryJobs(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = str(Path(tmp.name) / 'synthetic.sqlite3')
        with MemoryStore(self.db):
            pass

    async def test_disconnect_and_check_the_same_result_without_restarting(self):
        entered, finish = Event(), Event()
        self.addCleanup(finish.set)
        invocations = []

        def run(query):
            invocations.append(query)
            entered.set()
            if not finish.wait(5):
                raise RuntimeError('fixture was not released')
            return {'answer': 'Сеанс в 19:30.', 'answer_accepted': True}

        jobs = QueryJobs(self.db, run, lambda **_: None, wait_seconds=0.10)
        async with jobs.lifespan():
            origin = asyncio.create_task(jobs(query='Когда сеанс?', query_request_id='fixture-1'))
            self.assertTrue(await asyncio.to_thread(entered.wait,1))
            origin.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await origin
            same = await jobs(query='Когда сеанс?', query_request_id='fixture-1')
            self.assertEqual(same['query_state'],'running')
            self.assertFalse(same['answer_accepted'])
            key = same['query_job_id']
            with self.assertRaises(ValueError):
                await jobs(query='Другой вопрос?', query_request_id='fixture-1')
            self.assertEqual((await jobs(query_job_id=key))['query_state'],'running')
            finish.set()
            for _ in range(30):
                result = await jobs(query_job_id=key)
                if result['query_state']=='completed':
                    break
                await asyncio.sleep(0.03)
            self.assertEqual(result['answer'],'Сеанс в 19:30.')
            self.assertEqual(result['query_job_id'],key)
            self.assertEqual((await jobs(query='Когда сеанс?',query_request_id='fixture-1')),result)
            self.assertEqual(invocations,['Когда сеанс?'])

        # The completed result survives a new HTTP/worker instance.
        restarted = QueryJobs(self.db, lambda **_: self.fail('must not repeat the completed query'),
                              lambda **_: None)
        async with restarted.lifespan():
            self.assertEqual(await restarted(query_job_id=key),result)

    async def test_ready_answer_without_waiting_behind_generation(self):
        entered, finish = Event(), Event()
        self.addCleanup(finish.set)
        calls=[]
        def run(query):
            calls.append(query)
            entered.set()
            finish.wait(5)
            return {'answer_accepted': True}
        def ready(query):
            if query=='Уже отвечали?':
                return {'answer_accepted': True,'answer':'Да.'}
            return None
        jobs = QueryJobs(self.db,run,ready,wait_seconds=0.05)
        async with jobs.lifespan():
            pending = await jobs(query='Долгий вопрос?')
            self.assertIn(pending['query_state'],('queued','running'))
            self.assertTrue(await asyncio.to_thread(entered.wait,1))
            direct = await jobs(query='Уже отвечали?')
            self.assertEqual(direct,{'answer_accepted':True,'answer':'Да.','query_state':'completed'})
            self.assertEqual(calls,['Долгий вопрос?'])
            finish.set()

    async def test_direct_ready_without_request_id_does_not_write_question_receipts(self):
        from .thought_store import ThoughtStore
        with MemoryStore(self.db) as memory:
            thoughts=ThoughtStore(memory)
            saved=thoughts.publish('Existing answer.',question='Original?',
                origin={'kind':'inference'},metadata={'verification':'accepted'})
            thoughts.save_question_check(saved,'Existing alias?','applicability-only')
            with memory.transaction() as db:
                before=[tuple(row) for row in db.execute('SELECT * FROM memory_thought_reuse_checks')]
        def ready(query):
            return {'answer_accepted':True,'answer':'Existing answer.',
                    'view_id':saved.id,'version_id':saved.version}
        def no_model(query):
            self.fail('ready path must not call generation')
        jobs=QueryJobs(self.db,no_model,ready)
        async with jobs.lifespan():
            for question in ('Original?', 'Existing alias?'):
                returned=await jobs(query=question)
                self.assertEqual((returned['view_id'],returned['version_id']),(saved.id,saved.version))
                self.assertNotIn('query_job_id',returned)
        with MemoryStore(self.db) as memory:
            with memory.transaction() as db:
                self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM memory_thought_reuse_checks')],before)
                self.assertEqual(tuple(db.execute('SELECT COUNT(*) FROM memory_interactive_queries').fetchone()),(0,))

    async def test_version_conflict_reuses_job_id_and_preserves_receipt(self):
        from .thought_store import ThoughtConflict
        invocations = []
        def run(query):
            invocations.append(query)
            if len(invocations) == 1:
                raise ThoughtConflict('fixture moved')
            return {'answer_accepted': True, 'answer': 'Updated'}
        jobs = QueryJobs(self.db, run, lambda **_: None, wait_seconds=0.05)
        async with jobs.lifespan():
            first = await jobs(query='Question?', query_request_id='same-id')
            key = first['query_job_id']
            for _ in range(35):
                result = await jobs(query_job_id=key)
                if result['query_state'] == 'completed':
                    break
                await asyncio.sleep(.04)
            self.assertEqual(result['query_job_id'], key)
            self.assertEqual(result['answer'], 'Updated')
            self.assertEqual(invocations, ['Question?'] * 2)
            self.assertEqual(await jobs(query='Question?', query_request_id='same-id'), result)
            with sqlite3.connect(self.db) as c:
                self.assertEqual(c.execute(
                    "SELECT id,version_conflicts,state FROM memory_interactive_queries").fetchall(),
                    [(key,1,'completed')])

    async def test_worker_restart_reports_interrupted_without_silent_reexecution(self):
        jobs = QueryJobs(self.db,lambda **_: self.fail('must not repeat interrupted model work'),
                         lambda **_: None)
        jobs._init()
        with sqlite3.connect(self.db) as c:
            c.execute("INSERT INTO memory_interactive_queries(id,request_key,arguments,state,result,created) VALUES('old',NULL,'{}','running',NULL,0)")
        async with jobs.lifespan():
            result = await jobs(query_job_id='old')
            self.assertEqual(result['query_state'],'failed')
            self.assertEqual(result['answer_error']['code'],'worker_interrupted')

    async def test_capture_handoff_requires_admitted_server_record(self):
        from .queue import CaptureQueue

        with MemoryStore(self.db) as store:
            queue = CaptureQueue(store)
            local = queue.capture_event('approved', 'fixture-1', 'When does paper arrive?',
                                        source='fixture://local', scope='fixture')
            foreign = queue.capture_event('foreign', 'fixture-2', 'Unrelated question',
                                          source='fixture://foreign', scope='fixture')
        calls = []

        def run(**arguments):
            calls.append(arguments)
            return {'answer_accepted': True}

        jobs = QueryJobs(self.db, run, lambda **_: None)
        async with jobs.lifespan():
            with self.assertRaises(PermissionError):
                await jobs.submit_capture_question(local.id, 'What date is the delivery expected?')
        jobs = QueryJobs(self.db, run, lambda **_: None, capture_session_id='approved')
        async with jobs.lifespan():
            for event_id in (foreign.id, 'invented'):
                with self.assertRaises(PermissionError):
                    await jobs.submit_capture_question(event_id, 'When does paper arrive?')
            with self.assertRaises(ValueError):
                await jobs(query='Public request', query_request_id='capture-' + local.id)
            first = await jobs.submit_capture_question(local.id, 'What date is the delivery expected?')
            again = await jobs.submit_capture_question(local.id, 'What date is the delivery expected?')
            self.assertEqual(first['query_job_id'], again['query_job_id'])
            self.assertEqual(first['query_state'], 'completed')
        self.assertEqual(calls, [{'query': 'What date is the delivery expected?', 'scope': 'fixture',
                                  'request_session_id': 'approved',
                                  'recorded_as_of': local.recorded_at}])
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM memory_interactive_queries').fetchone(), (1,))

    async def test_http_capture_uses_one_query_job_for_a_rephrased_question(self):
        await self._check_http_capture(frozen=False)

    async def test_deferred_worker_requires_and_forwards_the_admitted_factory(self):
        from unittest.mock import AsyncMock, patch
        from .mcp_server import ServiceConfig, run_worker

        config = ServiceConfig(db=self.db, provider='codex', model='gpt-6.2-sol',
                               processing_session_ids=('approved',))
        with patch.dict('os.environ', {'ASSERTION_MEMORY_LOCAL_CAPTURE_QUERY_SESSION': 'approved'}):
            with self.assertRaisesRegex(ValueError, 'requires an admitted frozen cycle factory'):
                await asyncio.to_thread(run_worker, config)
            with patch('prototypes.assertion_memory.queue_session_control.worker_selection_changed',
                       return_value=False), patch(
                           'prototypes.assertion_memory.query_jobs.drain_capture_queries',
                           new_callable=AsyncMock) as drain:
                factory = object().__str__
                await asyncio.to_thread(run_worker, config, 1, capture_query_cycle=factory)
                drain.assert_awaited_once_with(config, 'approved', 1, capture_query_cycle=factory)

    async def test_http_factory_refuses_opt_in_without_an_admitted_cycle(self):
        from .http_server import create_http_app
        from .mcp_server import ServiceConfig

        with self.assertRaisesRegex(ValueError, 'requires an admitted frozen cycle factory'):
            create_http_app(ServiceConfig(db=self.db, provider='codex', model='gpt-6.2-sol'), 'x' * 32,
                            '127.0.0.1:8793', background=False, capture_query_session='approved')

    async def test_http_capture_uses_the_frozen_agent_cycle(self):
        await self._check_http_capture(frozen=True)

    async def test_http_capture_agent_reuses_an_admitted_answer(self):
        await self._check_http_capture(frozen=True, reuse=True)

    async def test_http_capture_updates_a_paraphrased_subject(self):
        await self._check_http_capture(frozen=True, target_verdict='same')

    async def test_http_capture_keeps_a_different_subject_separate_without_read_edge(self):
        await self._check_http_capture(frozen=True, target_verdict='different')

    async def _check_http_capture(self, *, frozen, reuse=False, target_verdict=None):
        import socket

        import uvicorn
        from httpx import AsyncClient

        from .http_server import create_http_app
        from .mcp_server import ServiceConfig

        original = 'The stationery delivery is expected, but no date has been given.'
        question = 'When will the stationery delivery arrive?'
        calls, inputs, operations = [], [], []
        generator_starts = []

        def model(request):
            self.assertEqual(request.task, 'Formulate one question from a captured source')
            self.assertEqual(request.records, ({'role': 'source', 'text': original},))
            self.assertEqual(request.response_schema['required'], ['question'])
            inputs.append(request.records[0]['text'])
            if frozen:
                operations.append(('extractor', 'formulate'))
            return json.dumps({'question': question})

        def formulate(prompt):
            return formulate_capture_question(model, prompt)

        from .thought_service import ThoughtService
        from .thought_store import ThoughtStore

        stages = []
        answer = 'The stationery delivery date is unknown.'

        def answer_model(request):
            stages.append(request.task)
            if request.task == 'Construct thought':
                return json.dumps({'thought': {
                    'text': answer, 'question': None, 'support_fragments': [0]},
                    'needs_detail': None})
            self.assertEqual(request.task, 'Verify thought')
            return json.dumps({'verdict': 'accept', 'text': 'The source has no date.'})

        cycle_factory = None
        if frozen:
            from contextlib import contextmanager
            from .frozen_application_cycle import FrozenApplicationCycle
            from .queue import CaptureQueue

            with MemoryStore(self.db) as store:
                source = CaptureQueue(store).capture_event(
                    'approved', 'prior', 'The stationery order is confirmed.',
                    source='fixture://prior', scope='fixture')
                prior_question = {
                    'same': 'What is the expected arrival date?',
                    'different': 'How many packages are in the stationery order?',
                }.get(target_verdict, question if reuse else None)
                prior = ThoughtStore(store).publish(
                    answer if reuse else ('The stationery order contains 12 packages.'
                                          if target_verdict == 'different' else source.prompt),
                    question=prior_question,
                    bases=[{'event_id': source.id}],
                    metadata={'verification': 'accepted'} if reuse or target_verdict else None)
                foreign_source = CaptureQueue(store).capture_event(
                    'foreign', 'earlier', 'Foreign-only delivery fixture.',
                    source='fixture://foreign', scope='fixture')
                future_source = CaptureQueue(store).capture_event(
                    'approved', 'future', 'Future-only delivery fixture.',
                    source='fixture://future', scope='fixture', recorded_at='2099-01-01T00:00:00Z')

            dispatch_read = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                             'params': {'name': 'frozen_capture', 'arguments': {}}}
            saved = {}
            test = self

            class Session:
                def __init__(self, ident):
                    self.ident = ident

                def turn(self, request, *, tools, dispatch):
                    operation = request['operation']
                    operations.append((self.ident, operation))
                    if operation == 'research':
                        test.assertEqual({tool['name'] for tool in tools}, {'frozen_capture','frozen_validate'})
                        def request_read(**args):
                            return dispatch({**dispatch_read, 'params': {
                                'name': 'frozen_capture', 'arguments': args}})
                        def read(**args):
                            return json.loads(request_read(**args)['result']['content'][0]['text'])
                        test.assertIn('error', request_read(action='source', id=foreign_source.id))
                        test.assertIn('error', request_read(action='source', id=future_source.id))
                        result = read(action='search', query=question)
                        test.assertIn(prior.id, [row['id'] for row in result['thoughts']])
                        test.assertIn('links', read(action='links', id=prior.id))
                        prior_data = read(action='thought', id=prior.id)
                        saved['late_read'] = lambda: request_read(action='thought', id=prior.id)
                        if reuse:
                            return {'reuse_id': prior.id}
                        options = [f['option'] for row in prior_data['support']
                                   for f in row.get('fragments', [])]
                        packets = [read(action='source', id=key) for key in result['sources']]
                        opened = json.dumps(packets)
                        test.assertIn(original, opened)
                        test.assertNotIn(foreign_source.prompt, opened)
                        test.assertNotIn(future_source.prompt, opened)
                        test.assertIn('error', request_read(action='arbitrary_read', id=prior.id))
                        saved['late_read'] = lambda: request_read(action='thought', id=prior.id)
                        raw_options = [f['option'] for packet in packets for row in packet
                                       for f in row.get('fragments', [])]
                        options = raw_options if target_verdict == 'different' else options + raw_options
                        test.assertGreaterEqual(len(options), 1)
                        saved['options'] = options
                        return {'thoughts': [{'text': 'It arrives on Friday.', 'question': None,
                                              'support_fragments': options}], 'needs_detail': None,
                                **({'target_id': prior.id} if target_verdict else {})}
                    test.assertEqual([item['name'] for item in tools], ['frozen_validate'] if operation=='repair' else [])
                    test.assertIn('error', saved['late_read']())
                    if operation == 'repair':
                        check=dispatch({**dispatch_read,'params':{'name':'frozen_validate',
                            'arguments':{'proposal':{'thoughts':[],'target_id':'unknown'}}}})
                        test.assertFalse(json.loads(check['result']['content'][0]['text'])['valid'])

                        return {'0': {'thoughts': [{'text': answer, 'question': None,
                                                   'support_fragments': saved['options']}],
                                      'needs_detail': None}}
                    test.assertIn('error', dispatch(dispatch_read))
                    if operation == 'verify_target':
                        test.assertEqual((request['target']['id'], request['target']['version']),
                                         (prior.id, prior.version))
                        if reuse:
                            test.assertEqual(request['target']['question'], request['question'])
                            test.assertTrue(request['code_validation']['exact_question'])
                            return {'verdict':'same'}
                        test.assertNotEqual(request['target']['question'], request['question'])
                        return {'verdict': target_verdict}
                    draft = request['offered'][0][1]
                    if draft['text'] != answer:
                        return {'accepted': [], 'objections': [
                            {'slot': 0, 'option': saved['options'][0], 'reason': 'unsupported_claim'}]}
                    return {'accepted': [0], 'objections': []}

            @contextmanager
            def generator():
                generator_starts.append('generator')
                yield Session('generator')

            reviewer_starts = []

            @contextmanager
            def reviewer():
                reviewer_starts.append('reviewer')
                yield Session('reviewer')

            def cycle_factory(context_id):
                test.assertRegex(context_id, r'^[0-9a-f]{32}$')
                with sqlite3.connect(self.db) as db:
                    row = db.execute(
                        'SELECT arguments, state FROM memory_interactive_queries WHERE id=?', (context_id,)
                    ).fetchone()
                test.assertIsNotNone(row)
                arguments, state = row
                test.assertEqual(state, 'running')
                test.assertEqual(json.loads(arguments)['request_session_id'], 'approved')
                return FrozenApplicationCycle(generator, reviewer)

        def query_model(request):
            if not frozen:
                return answer_model(request)
            if request.task == 'Navigate thought graph':
                return json.dumps({'action': 'focus', 'quote': prior.text, 'question': None, 'text': 'Same order.'})
            if request.task == 'Check ready thought':
                return json.dumps({'verdict': 'build', 'question': None, 'text': 'Use the new capture.'})
            self.fail(f'Unexpected non-frozen draft call: {request.task}')

        def run(**args):
            calls.append(args)
            with MemoryStore(self.db) as store:
                return ThoughtService(store, query_model, capture_query_cycle=cycle_factory).query(
                    **args, capture_bound=True)

        jobs = QueryJobs(self.db, run, lambda **_: None, capture_session_id='approved',
                         capture_question=formulate)
        token = 'synthetic-http-token-' + 'x' * 32
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        host = f'127.0.0.1:{port}'
        app = create_http_app(ServiceConfig(db=self.db, provider='none'), token,
                              host, port=port, background=False, capture_query_jobs=jobs)
        server = uvicorn.Server(uvicorn.Config(app, log_level='critical', access_log=False))

        async def stop_server(task):
            server.should_exit = True
            await asyncio.wait_for(task, 5)

        task = asyncio.create_task(server.serve(sockets=[listener]))
        self.addAsyncCleanup(stop_server, task)
        async with asyncio.timeout(5):
            while not server.started:
                await asyncio.sleep(.01)

        async with AsyncClient(base_url='http://' + host, trust_env=False) as client:
            async def submit(session, message):
                response = await client.post('/mcp', headers={
                    'Authorization': 'Bearer ' + token, 'Accept': 'application/json, text/event-stream',
                }, json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
                    'name': 'memory_capture_message', 'arguments': {
                        'session_id': session, 'message_id': message, 'actor_id': 'fixture-user',
                        'role': 'user', 'position': 0, 'scope': 'fixture',
                        'source': 'fixture://capture', 'text': original}}})
                self.assertEqual(response.status_code, 200)
                payload = response.json()['result']
                self.assertFalse(payload.get('isError'), payload.get('content'))
                return payload.get('structuredContent') or json.loads(payload['content'][0]['text'])

            local = await submit('approved', 'local')
            replay = await submit('approved', 'local')
            foreign = await submit('foreign', 'foreign')
            self.assertEqual(local['event']['id'], replay['event']['id'])
            for rejected in ('invented', foreign['event']['id']):
                with self.assertRaises(PermissionError):
                    await jobs.submit_capture_question(rejected)
        self.assertEqual(inputs, [original])
        self.assertEqual(calls, [{'query': question, 'scope': 'fixture',
                                  'request_session_id': 'approved',
                                  'recorded_as_of': local['event']['recorded_at']}])
        with sqlite3.connect(self.db) as db:
            job_id, key, state = db.execute(
                'SELECT id, request_key, state FROM memory_interactive_queries'
            ).fetchone()
            self.assertEqual((key, state), ('capture-' + local['event']['id'], 'completed'))
        completed = await jobs(query_job_id=job_id)
        self.assertTrue(completed['answer_accepted'], completed)
        self.assertEqual(completed['answer'], answer)
        self.assertEqual(await jobs.submit_capture_question(local['event']['id']), completed)
        self.assertEqual(await jobs(query_job_id=job_id), completed)
        if frozen:
            self.assertEqual(generator_starts, ['generator'])
            self.assertEqual(reviewer_starts, ['reviewer'])
            expected = [('extractor', 'formulate'), ('generator', 'research')]
            if not reuse:
                expected += [('reviewer', 'verify'), ('generator', 'repair'), ('reviewer', 'verify')]
            if target_verdict or reuse:
                expected.append(('reviewer', 'verify_target'))
            self.assertEqual(operations, expected)
        else:
            self.assertEqual(stages, ['Construct thought', 'Verify thought'])
        with MemoryStore(self.db) as store:
            heads = ThoughtStore(store).list_thoughts()
            if reuse:
                self.assertEqual([(row.id, row.version) for row in heads], [(prior.id, prior.version)])
                self.assertEqual(heads[0].text, answer)
                return
            if target_verdict == 'same':
                self.assertEqual([(row.id, row.version) for row in heads], [(prior.id, prior.version + 1)])
                self.assertEqual(ThoughtStore(store).get(prior.id, prior.version), prior)
            elif frozen:
                self.assertEqual(len(heads), 2)
                heads = [row for row in heads if row.id != prior.id]
            head, = heads
            self.assertEqual(head.text, answer)
            self.assertIn(local['event']['id'], {b.get('event_id') for b in head.bases})
            self.assertNotIn('selection_context', head.metadata)
        if frozen:
            from prototypes.assertion_memory.browser_api.providers.canonical_thoughts import capture
            edges = capture(Path(self.db), 'assertion-memory')['edges']
            if target_verdict == 'different':
                self.assertEqual(edges, [])
                return
            edge, = edges
            self.assertEqual(edge['relation_type'], 'derivation')
            self.assertEqual(edge['source_ref']['thought_id'], head.id)
            self.assertEqual(edge['target_ref']['thought_id'], prior.id)
            self.assertEqual(edge['source_ref']['version'], head.version)
            self.assertEqual(edge['target_ref']['version'], prior.version)

    async def test_capture_snapshot_filters_sources_and_seals_before_review(self):
        from unittest.mock import patch

        from .queue import CaptureQueue
        from .thought_engine import ThoughtEngine
        from .thought_selection import ThoughtSelection
        from .thought_store import ThoughtStore

        with MemoryStore(self.db) as memory:
            queue = CaptureQueue(memory)
            own = queue.capture_event('approved', 'earlier', 'Paper delivery was discussed.',
                                      source='fixture://earlier', scope='fixture')
            foreign = queue.capture_event('foreign', 'foreign', 'Foreign delivery details.',
                                          source='fixture://foreign', scope='fixture')
            pivot = queue.capture_event('approved', 'pivot', 'No date was confirmed.',
                                        source='fixture://pivot', scope='fixture')
            store = ThoughtStore(memory)
            left = store.publish('Paper was ordered.', bases=[{'event_id': own.id}])
            right = store.publish('The date is unknown.', bases=[{'event_id': pivot.id}])
            from datetime import datetime, timezone
            snapshot = ThoughtSelection(store, scope='fixture', session_id='approved',
                                        recorded_as_of=datetime.now(timezone.utc).isoformat(), capture_bound=True)
            self.assertIn(left.id, {r.id for r in snapshot.list_thoughts()})
            self.assertIn(right.id, {r.id for r in snapshot.list_thoughts()})
            store.connect(left.id, right.id, 'New edge')
            self.assertEqual(len(store.links()), 1)
            with patch.object(store, 'links', side_effect=AssertionError('live links were read')):
                self.assertEqual(snapshot.links(), [])
            late = queue.capture_event('approved', 'late', 'Later information.',
                                       source='fixture://late', scope='fixture',
                                       recorded_at=own.recorded_at)
            engine = ThoughtEngine(snapshot, None)
            self.assertTrue(engine._raw_packet(own.id))
            self.assertFalse(engine._raw_packet(foreign.id))
            self.assertFalse(engine._raw_packet(late.id))

            def verify(task, records, bases, instructions, **kwargs):
                self.assertEqual(task, 'Verify thought')
                with self.assertRaises(PermissionError):
                    engine._raw_packet(own.id)
                with self.assertRaises(PermissionError):
                    snapshot.links()
                self.assertEqual(bases, [{'event_id': own.id}])
                return {'verdict': 'accept'}

            with patch.object(engine, '_call', side_effect=verify):
                verdict = engine._review_with_originals([], [], [{'event_id': own.id}], '', None, [])
            self.assertEqual(verdict['verdict'], 'accept')
            with self.assertRaises(PermissionError):
                snapshot.publish('Forbidden', bases=[{'event_id': foreign.id}])
            thought = snapshot.publish('No delivery date was confirmed.', bases=[{'event_id': own.id}])
            self.assertEqual(thought.bases[0]['event_id'], own.id)

    async def test_deferred_source_agent_precedes_formulation_and_does_not_repeat(self):
        from contextlib import contextmanager
        from functools import partial
        from .frozen_application_cycle import FrozenApplicationCycle
        from .mcp_server import ServiceConfig
        from .queue import CaptureQueue
        from .query_jobs import extract_deferred_capture

        cfg = ServiceConfig(db=self.db, provider='none')
        text = 'The loading gate opens at seven.'
        with MemoryStore(self.db) as store:
            cfg.service(store)
            event = CaptureQueue(store).capture_event('approved', 'fixture-extract', text,
                source='fixture://deferred', scope='fixture', defer_to_query=True)
        stages = []

        class Agent:
            def __init__(self, role):
                self.role = role

            def turn(self, request, *, tools, dispatch):
                stages.append((self.role, request['operation']))
                if self.role == 'extractor':
                    return {'thoughts': [{'text': text, 'question': None,
                                          'support_fragments': [0]}], 'needs_detail': None}
                if request['operation'] == 'source_coverage':
                    return {'omissions': []}
                return {'accepted': [0], 'objections': []}

        @contextmanager
        def opened(role):
            yield Agent(role)

        def cycle(context_id):
            self.assertEqual(context_id, event.id)
            return FrozenApplicationCycle(lambda: opened('extractor'), lambda: opened('source_reviewer'))

        def formulate(material):
            packet = json.loads(material)
            self.assertEqual(packet['source'], text)
            self.assertEqual(packet['verified_meanings'][0]['text'], text)
            stages.append(('formulator', 'questions'))
            return ['When does the loading gate open?']

        jobs = QueryJobs(self.db, lambda **_: {'answer_accepted': True}, lambda **_: None,
                         capture_session_id='approved', capture_question=formulate)
        extraction = partial(extract_deferred_capture, cfg, 'approved', capture_query_cycle=cycle)
        async with jobs.lifespan():
            first = await jobs.submit_capture_questions(event.id, extract=extraction)
            replay = await jobs.submit_capture_questions(event.id, extract=extraction)
            self.assertEqual(first, replay)
            self.assertEqual(len(first), 1)
        self.assertEqual(stages, [('extractor', 'construct'), ('source_reviewer', 'verify'),
                                  ('source_reviewer', 'source_coverage'), ('formulator', 'questions')])
        with self.assertRaisesRegex(RuntimeError, 'already dispatched'):
            await asyncio.to_thread(extraction, event.id)

    async def test_reviewed_finalized_thought_questions_use_the_normal_queue_once(self):
        from contextlib import contextmanager
        from functools import partial
        from .frozen_application_cycle import FrozenApplicationCycle
        from .mcp_server import ServiceConfig
        from .queue import CaptureQueue
        from .query_jobs import extract_deferred_capture

        cfg = ServiceConfig(db=self.db, provider='none')
        raw = 'Reminder: members arrive at seven near the harbor. Registration closes tonight.'
        accepted = 'Members arrive at seven near the harbor.'
        query = 'Where do members arrive?'
        with MemoryStore(self.db) as store:
            cfg.service(store)
            event = CaptureQueue(store).capture_event(
                'approved', 'reviewed-followup', raw, source='fixture://reviewed',
                scope='fixture', defer_to_query=True)
        calls, operations = [], []

        class Agent:
            def __init__(self, role):
                self.role = role

            def turn(self, request, *, tools, dispatch):
                op = request['operation']
                operations.append((op, self.role))
                if op == 'construct':
                    return {'thoughts': [{'text': accepted, 'question': None,
                                          'support_fragments': [0]}], 'needs_detail': None}
                if op == 'verify':
                    return {'accepted': [0], 'objections': []}
                if op == 'source_coverage':
                    return {'omissions': []}
                case.assertNotIn(raw, str(request))
                case.assertEqual(tools, ())
                if op == 'followup_draft':
                    case.assertEqual(request['thoughts'], [{'slot': 0, 'text': accepted}])
                    return {'groups': [{'slot': 0, 'questions': []}]}
                case.assertEqual(op, 'followup_verify')
                return {'edits': [{'slot': 0, 'index': None, 'action': 'add', 'question': query,
                                  'basis': 'harbor', 'reason': 'missing_meaning'}]}

        case = self

        @contextmanager
        def opened(role):
            yield Agent(role)

        def cycle(context_id):
            self.assertEqual(context_id, event.id)
            return FrozenApplicationCycle(lambda: opened('generator'), lambda: opened('reviewer'))

        def answer(**args):
            calls.append(args)
            return {'answer_accepted': True}

        plan = partial(extract_deferred_capture, cfg, 'approved', capture_query_cycle=cycle,
                       reviewed_questions=True)
        jobs = QueryJobs(self.db, answer, lambda **_: None, capture_session_id='approved')
        async with jobs.lifespan():
            first, = await jobs.submit_capture_questions(event.id, plan=plan)
            self.assertEqual(await jobs.submit_capture_questions(event.id, plan=plan), [first])
            while (result := await jobs(query_job_id=first))['query_state'] in ('queued', 'running'):
                await asyncio.sleep(.01)
            self.assertTrue(result['answer_accepted'])
        self.assertEqual(calls, [dict(query=query, scope='fixture', request_session_id='approved',
                                      recorded_as_of=event.recorded_at)])
        self.assertEqual(operations, [('construct', 'generator'), ('verify', 'reviewer'),
                                      ('source_coverage', 'reviewer'),
                                      ('followup_draft', 'generator'), ('followup_verify', 'reviewer')])

    async def test_one_capture_plans_two_independent_jobs_once(self):
        from .queue import CaptureQueue

        source = 'The lift opens at seven. Staff must leave bicycles outside.'
        expected = ['When does the lift open?', 'Where must staff leave bicycles?']
        with MemoryStore(self.db) as store:
            raw = CaptureQueue(store).capture_event('approved', 'fixture-two', source,
                                                  source='fixture://two', scope='fixture')
        plans, calls = [], []

        def model(request):
            plans.append(request)
            return json.dumps({'questions': [*expected, expected[0].upper()]})

        def run(**args):
            calls.append(args)
            return {'answer_accepted': True}

        jobs = QueryJobs(self.db, run, lambda **_: None, capture_session_id='approved',
                         capture_question=lambda prompt: formulate_capture_questions(model, prompt))
        async with jobs.lifespan():
            first = await jobs.submit_capture_questions(raw.id)
            replay = await jobs.submit_capture_questions(raw.id)
            self.assertEqual(first, replay)
            self.assertEqual(len(first), 2)
            for job in first:
                while (result := await jobs(query_job_id=job))['query_state'] in ('queued', 'running'):
                    await asyncio.sleep(.01)
                self.assertTrue(result['answer_accepted'])
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].records, ({'role': 'source', 'text': source},))
        self.assertEqual([call['query'] for call in calls], expected)
        self.assertEqual({(call['scope'], call['request_session_id'], call['recorded_as_of'])
                          for call in calls}, {('fixture', 'approved', raw.recorded_at)})

    async def test_capture_replay_keeps_double_digit_jobs_in_submission_order(self):
        from .queue import CaptureQueue

        with MemoryStore(self.db) as store:
            raw = CaptureQueue(store).capture_event(
                'approved', 'fixture-many', 'Fixture source.', source='fixture://many', scope='fixture')
        questions = [f'What about detail {i}?' for i in range(12)]
        plans = []

        def formulate(prompt):
            plans.append(prompt)
            return questions

        jobs = QueryJobs(self.db, lambda **_: {'answer_accepted': True}, lambda **_: None,
                         capture_session_id='approved', capture_question=formulate)
        async with jobs.lifespan():
            initial = await jobs.submit_capture_questions(raw.id)
            replay = await jobs.submit_capture_questions(raw.id)
            self.assertEqual(len(set(initial)), 12)
            self.assertEqual(replay, initial)
            self.assertEqual(plans, [raw.prompt])

    async def test_explicit_unknown_survives_alongside_established_fact(self):
        source = 'The reservoir passed inspection. The next inspection date has not been set.'
        questions = ['Did the reservoir pass inspection?', 'When is the next reservoir inspection?']

        def model(request):
            self.assertIn('give that detail its own question', request.instructions)
            self.assertIn('Do not treat unrelated silence as a gap', request.instructions)
            return json.dumps({'questions': questions})

        self.assertEqual(formulate_capture_questions(model, source), questions)

    async def test_verified_exact_thought_basis_projects_one_derivation_edge(self):
        from prototypes.assertion_memory.browser_api.providers.canonical_thoughts import capture

        from .queue import CaptureQueue
        from .thought_engine import ThoughtEngine
        from .thought_store import ThoughtStore

        with MemoryStore(self.db) as memory:
            queue = CaptureQueue(memory)
            first = queue.capture_event('fixture', 'inspection', 'The reservoir passed inspection.',
                                        source='fixture://inspection')
            second = queue.capture_event('fixture', 'schedule', 'The next inspection is on Monday.',
                                         source='fixture://schedule')
            store = ThoughtStore(memory)
            prior = store.publish(first.prompt, bases=[{'event_id': first.id}])
            stages = []

            def model(request):
                stages.append(request.task)
                if request.task == 'Construct thought':
                    options = [f['option'] for r in request.records for f in r.get('fragments', [])]
                    return json.dumps({'thought': {'text': 'The reservoir passed and is due for inspection on Monday.',
                                                  'question': None, 'support_fragments': options},
                                       'needs_detail': None})
                self.assertEqual(request.task, 'Verify thought')
                return json.dumps({'verdict': 'accept', 'text': 'Both cited statements support the answer.'})

            engine = ThoughtEngine(store, model)
            answer, = engine._construct(
                [{'role': 'material', 'text': prior.text}, {'role': 'material', 'text': second.prompt}],
                [engine._basis(prior), {'event_id': second.id}], question='What happened and what comes next?')
            self.assertEqual(stages, ['Construct thought', 'Verify thought'])
            self.assertEqual({b.get('thought_id') for b in answer.bases}, {None, prior.id})

        graph = capture(Path(self.db), 'assertion-memory')
        edge, = graph['edges']
        self.assertEqual(edge['relation_type'], 'derivation')
        self.assertEqual(edge['source_ref'], {'thought_id': answer.id, 'version': answer.version})
        self.assertEqual(edge['target_ref'], {'thought_id': prior.id, 'version': prior.version})
