"""Live provider gate for one synthetic PG source batch over the reviewed runtime."""
import argparse
import asyncio
from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import sys
import stat
from time import monotonic
from uuid import uuid4

from httpx import AsyncClient
from prototypes.assertion_memory.browser_listener import browser_listener
from prototypes.assertion_memory.capture_batch import run_next
from prototypes.assertion_memory.native_failure_diagnostics import native_failure_log_record
from prototypes.assertion_memory.pg_isolated_runtime import external_cycle_factory
from prototypes.assertion_memory.pg_launch_readiness import mounted_connections
from prototypes.assertion_memory.pg_sealed_profile import PACKAGE
from prototypes.assertion_memory.pg_stock_intake_review import ProtectedPGAttributedReview, _sql, make_bound_review
from prototypes.assertion_memory.portable_runtime import Settings


async def check(args):
    preflight = Settings.load(os.environ, storage_preflight=True)
    if (preflight['stage'], preflight['migration_version'], preflight['review_only']) != ('test',73,True):
        raise ValueError('expected verified isolated PG73 candidate')
    config = json.loads(Path(os.environ['ASSERTION_RUNTIME_CONFIG']).read_text())
    schema = config['storage']['postgres']['schema']
    roles = mounted_connections('test', unix_only=True)
    if _sql(roles['capture'], "SELECT current_database(),inet_server_addr() IS NULL") != ('assertion_pg73_sol_fixture',True):
        raise ValueError('expected separate synthetic Sol database')
    identity = (os.environ['ASSERTION_RUNTIME_RELEASE'], os.environ['ASSERTION_RUNTIME_GENERATION'])
    sys.path.insert(0, str(PACKAGE / 'tools/assertion-memory-hosted-mcp'))
    relay = importlib.import_module('vm_relay')
    assert Path(relay.__file__).resolve() == PACKAGE / 'tools/assertion-memory-hosted-mcp/vm_relay.py'

    session = 'pg72-sol-legacy'
    scope = 'pg72-sol-owner'
    stream = 'pg72-sol-stream'
    epoch = 'pg72-sol-epoch'
    bearer = sha256(b'pg72-synthetic-live-provider-fixture').hexdigest()
    fingerprint = sha256(bearer.encode()).hexdigest()
    batch = sha256(b'pg72-sol-legacy-one').hexdigest()
    stats = {'turn_ids': {}, 'operations': [], 'tool_results': []}
    diagnostics = []
    cycle = external_cycle_factory(args.socket,args.remote_workdir,stats=stats,turn_timeout=args.turn_timeout)
    app = make_bound_review(relay, stage='test', schema=schema, issuer=roles['capture_issuer'],
                            exact_scope=(session, scope), identity=identity, machine_resolver=lambda: (fingerprint,))
    worker = ProtectedPGAttributedReview(schema, roles['capture'], cycle, session, scope,
                                         diagnostics=diagnostics)
    utterances = (
        ('source fixture', 'user', 'The fictional kettle is green.\nThe fictional stool is blue.'),
        ('assistant:fixture', 'assistant', 'The fictional stool is blue.'),
    )
    messages = [
        dict(session_id=session,scope=scope,message_id=f'pg72-sol-{index}',actor_id=actor,role=role,text=text,
             source='capture://pg72-sol/'+role,position=index,
             source_message_at=f'2035-04-02T00:00:0{index}+00:00',timezone='UTC',
             delivery=dict(stream_id=stream,epoch=epoch,seq=index))
        for index,(actor,role,text) in enumerate(utterances,1)
    ]

    started = monotonic()
    async with browser_listener(app, config['private_port']):
        async with AsyncClient(base_url=f"http://127.0.0.1:{config['private_port']}",trust_env=False,timeout=20) as client:
            async def request(op, arguments, expected=None):
                payload = dict(request_id=str(uuid4()),operation=op,arguments=arguments)
                if expected is not None:
                    payload['expected'] = expected
                response = await client.post('/memory-api-test',json=payload,
                                             headers={'Authorization':'Bearer '+bearer})
                response.raise_for_status()
                return response.json()
            catalog = await request('catalog', {})
            expected = {k: catalog[k] for k in ('release','generation','catalog_sha256')}
            receipt = (await request('memory_capture_batch', dict(batch_id=batch,messages=messages),expected))['result']
            assert [row['delivery']['acked_through'] for row in receipt['receipts']] == [1,2]
            try:
                committed = await asyncio.to_thread(run_next,None,None,lambda:False,_private_pg_review=worker)
            finally:
                failure = stats.get('first_native_failure')
                print(json.dumps(dict(event='model_and_worker_diagnostics',
                    acknowledged_model_turns=sum(map(len,stats['turn_ids'].values())),
                    attempted_provider_operations=len(stats['operations']),
                    worker=diagnostics,
                    native_failure=native_failure_log_record(failure) if failure is not None else None),
                    sort_keys=True),flush=True)
            if not committed:
                raise RuntimeError('synthetic PG live qualification did not commit')
            assert not await asyncio.to_thread(run_next, None, None, lambda:False, _private_pg_review=worker)
            terminal = _sql(roles['capture'],f'SELECT * FROM {schema}.scoped_attributed_terminal_receipt(%s,%s,%s)',
                            (batch,session,scope),fetchall=True)
            for entry, (actor,role,_) in zip(terminal,utterances,strict=True):
                assert entry[1:4] == (actor,role,'completed')
            assert sum(entry[4] for entry in terminal) > 0
            replay = (await request('memory_capture_batch',dict(batch_id=batch,messages=messages),expected))['result']
            assert [row['event'] for row in replay['receipts']] == [row['event'] for row in receipt['receipts']]
    counts = [len(turns) for turns in stats['turn_ids'].values()]
    assert sum(counts) > 0
    print(json.dumps(dict(model='gpt-6.2-sol', provider='openai', model_reply_source='live_app_server',
                          acknowledged_model_turns=sum(counts),
                          terminal_members=len(terminal), source_roles=[entry[2] for entry in terminal],
                          persisted_thoughts=sum(entry[4] for entry in terminal), replayed=True,
                          elapsed_seconds=round(monotonic()-started,3), generation=identity[1])))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket', required=True)
    parser.add_argument('--remote-workdir', required=True)
    parser.add_argument('--turn-timeout', type=float, default=180)
    options = parser.parse_args()
    socket = Path(options.socket)
    if (not socket.is_absolute() or socket.resolve() != socket or not socket.exists()
            or not stat.S_ISSOCK(socket.stat().st_mode) or not Path(options.remote_workdir).is_absolute()
            or options.turn_timeout <= 0):
        parser.error('absolute authorized socket and remote workdir, and positive timeout, required')
    asyncio.run(check(options))
