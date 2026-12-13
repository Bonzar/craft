"""Regression for the disposable PG74 fixture described in PG72-ISOLATED.md."""
import asyncio
from contextlib import nullcontext, redirect_stdout
from hashlib import sha256
import importlib
from io import StringIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from psycopg import connect

from pg72_runtime_regression import ScriptedCapture, fixture, setup
from pg72_sqlite_rehearsal import DATABASE, SCHEMA, check_projection, read_snapshot, restore
from prototypes.assertion_memory.capture_batch import run_next
from prototypes.assertion_memory.pg_stock_intake_review import ProtectedPGAttributedReview, make_bound_review


class SnapshotRollbackTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('ASSERTION_PG74_ROLLBACK_FIXTURE'), 'requires disposable PG74 rehearsal')
    def test_pre_cutover_snapshot_excludes_committed_pg_events(self):
        root = Path(os.environ['ASSERTION_PG74_ROLLBACK_FIXTURE']).resolve(strict=True)
        socket = root/'socket'
        self.assertTrue((socket/'.s.PGSQL.5432').is_socket())
        source = root/'source.sqlite3'
        image, rows = read_snapshot(source)
        digest = sha256(image).hexdigest()

        def connection(role='postgres'):
            return connect(host=str(socket), port=5432, dbname=DATABASE, user=role, autocommit=True,
                           connect_timeout=3, options='-c statement_timeout=8000')

        with connection() as pg:
            self.assertEqual(pg.execute(f"""SELECT current_database(),inet_server_addr() IS NULL,
                (SELECT max(version) FROM {SCHEMA}.memory_base_pg_migrations)""").fetchone(),
                             (DATABASE, True, 74))
            check_projection(pg,rows)
            self.assertEqual(pg.execute(f"SELECT digest FROM {SCHEMA}.pg72_sqlite_rehearsal").fetchone(),(digest,))
        seed = StringIO()
        with patch.dict(os.environ,{'ASSERTION_PG72_FIXTURE_RUN':'rollback-cutover'}), redirect_stdout(seed):
            lane = fixture('legacy_pair')
            setup('legacy_pair','seed')
        with connection() as pg:
            pg.execute(seed.getvalue())
        batch = sha256(lane['session'].encode()).hexdigest()
        fingerprint = sha256(lane['bearer'].encode()).hexdigest()
        relay_path = Path(__file__).resolve().parents[1]/'assertion-memory-hosted-mcp'
        with patch.object(sys,'path',[str(relay_path),*sys.path]):
            relay = importlib.import_module('vm_relay')
        self.assertEqual(Path(relay.__file__).resolve(),relay_path/'vm_relay.py')
        app = make_bound_review(relay,stage='test',schema=SCHEMA,
                issuer=lambda: connection('pg72_capture_issuer_test'),
                exact_scope=(lane['session'],lane['scope']),
                identity=('assertion-memory-v9.2.23',sha256(b'synthetic-pg74-rollback').hexdigest()),
                machine_resolver=lambda:(fingerprint,))

        async def admit():
            pair = [('user','source fixture','The kettle is green.\nThe stool is blue.'),
                    ('assistant','assistant:fixture','The stool is blue.')]
            messages = [dict(session_id=lane['session'],scope=lane['scope'],message_id=f'rollback-{i}',actor_id=actor,
                             role=role,text=text,source='capture://isolated/'+role,position=i,timezone='UTC',
                             source_message_at=f'2035-04-02T00:00:0{i}+00:00',
                             delivery=dict(stream_id=lane['stream'],epoch=lane['epoch'],seq=i))
                        for i,(role,actor,text) in enumerate(pair,1)]
            async with AsyncClient(transport=ASGITransport(app=app),base_url='http://fixture.invalid',
                                   headers={'Authorization':'Bearer '+lane['bearer']}) as client:
                async def post(operation,arguments,**extra):
                    response = await client.post('/memory-api-test',json=dict(
                        request_id=str(uuid4()),operation=operation,arguments=arguments,**extra))
                    response.raise_for_status()
                    return response.json()
                catalog = await post('catalog',{})
                expected = {k:catalog[k] for k in ('release','generation','catalog_sha256')}
                receipt = await post('memory_capture_batch',dict(batch_id=batch,messages=messages),expected=expected)
                self.assertEqual([row['delivery']['acked_through'] for row in receipt['result']['receipts']],[1,2])

        asyncio.run(admit())
        worker = ProtectedPGAttributedReview(SCHEMA,lambda:connection('pg72_capture_test'),
                    lambda:nullcontext(ScriptedCapture()),lane['session'],lane['scope'])
        self.assertTrue(run_next(None,None,lambda:False,_private_pg_review=worker))
        with connection() as pg, TemporaryDirectory(dir=root) as scratch:
            def published():
                return pg.execute(f"""SELECT e.id,r.delivery_seq,v.thought_id,v.version
                    FROM {SCHEMA}.memory_raw_events e
                    JOIN {SCHEMA}.memory_ingest_receipts r ON r.event_id=e.id
                    JOIN {SCHEMA}.memory_private_capture_thoughts p ON p.event_id=e.id
                    JOIN {SCHEMA}.memory_thought_versions v USING(thought_id)
                    WHERE e.session_id=%s ORDER BY r.delivery_seq""",(lane['session'],)).fetchall()
            post = published()
            self.assertEqual([(row[1],row[3]) for row in post],[(1,1),(2,1)])
            destination = Path(scratch)/'restored.sqlite3'
            restore(pg,destination,digest)
            self.assertEqual(destination.read_bytes(),image)
            self.assertEqual(read_snapshot(destination)[1],rows)
            self.assertEqual(published(),post)
        self.assertTrue({row[0] for row in post}.isdisjoint(row[0] for row in rows['memory_raw_events']))
        self.assertTrue({row[2] for row in post}.isdisjoint(row[0] for row in rows['memory_thought_versions']))


if __name__ == '__main__':
    unittest.main()
