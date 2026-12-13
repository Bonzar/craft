"""One native correction on disposable PG17, with fixture-only admission."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from test_pg74_scoped_update_contract import ScopedUpdateContract
from prototypes.assertion_memory.model import ModelRequest
from prototypes.assertion_memory.pg_scoped_update_review_worker import ScopedUpdateReviewWorker
from prototypes.assertion_memory.pg_sealed_profile import PACKAGE
from prototypes.assertion_memory.pg_source_scheduler_review import SourceScheduler
from prototypes.assertion_memory.turn_source.external_cycle import scoped_update_inference
from prototypes.assertion_memory.turn_source.external_transport import UnixWebSocketTransport


class NativeCorrection(ScopedUpdateContract):
    migration = 75
    database = 'assertion_pg75_sol_fixture'
    corrections = ('The kettle is red.',)

    def exercise_scope(self, connect, schema, scope, thought, inputs, corrections, admit):
        [(batch, source)], [text] = inputs, corrections
        profile = hashlib.sha256(b'pg75-native-single-fixture').hexdigest()
        role = 'pg74_scoped_worker_fixture_test'
        with connect() as db, connect(role) as scoped:
            self.assertEqual(scoped.execute("""SELECT proname FROM pg_proc p JOIN pg_namespace n
              ON n.oid=p.pronamespace WHERE n.nspname=%s AND has_function_privilege(p.oid,'EXECUTE')""",
                                            (schema,)).fetchall(), [('dispatch_scoped_update',)])
            event, _, receipt = db.execute(f'SELECT * FROM {schema}.scoped_update_source_receipt(%s,%s,%s)',
                                            (batch,*scope)).fetchone()
            self.assertEqual(event, source)
            db.execute(f"""INSERT INTO {schema}.memory_scoped_update_admissions VALUES
               (%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+interval '12 minutes')""",
                       (batch,role,profile,*scope,thought,receipt))

        model, main, checker = scoped_update_inference(os.environ['PG75_APPROVED_APP_SOCKET'],
                                                       os.environ['PG75_APPROVED_APP_WORKDIR'])
        phases = []

        def review_with_coverage(packet):
            verdict = checker(packet)
            phases.append('checker_terminal')
            if verdict.get('verdict', {}).get('decision') != 'yes':
                return verdict
            request = ModelRequest(
                'Review source material coverage',
                [{'role':'source', 'text':text}, {'role':'interpretation', 'text':packet['draft']['text']}],
                'Does the interpretation preserve the whole durable correction in this single source? '
                'Set covered to true only if it does. Do not use the previous version as evidence.',
                response_schema={'type':'object', 'properties':{'covered':{'type':'boolean'}},
                                 'required':['covered'], 'additionalProperties':False})
            if json.loads(model(request)) != {'covered':True}:
                raise AssertionError('live fixture coverage did not accept the correction')
            phases.append('coverage_terminal')
            return verdict

        def audited_main(catalog, draft):
            result = main(catalog, draft)
            phases.append('main_terminal')
            return result

        worker = ScopedUpdateReviewWorker(schema, lambda:connect('pg72_capture_test'),
                                          lambda:connect(role), *scope, profile, model, audited_main, review_with_coverage)
        self.assertEqual(worker._dispatch('next')['batch_id'], batch)
        starts = []
        original = UnixWebSocketTransport.call

        def bounded(connection, operation, *args, **kwargs):
            if operation == 'turn/start':
                if len(starts) == 5:
                    raise RuntimeError('native turn limit reached')
                starts.append(operation)
            return original(connection, operation, *args, **kwargs)

        async def run():
            scheduler = SourceScheduler((worker,))
            async with scheduler.lifespan() as task:
                async with asyncio.timeout(540):
                    while scheduler.completed != 1:
                        if task.done():
                            task.result()
                        await asyncio.sleep(.15)

        try:
            with patch.object(UnixWebSocketTransport, 'call', bounded):
                asyncio.run(run())
        finally:
            print(json.dumps({'turn_starts_attempted':len(starts), 'fixture_admission':True, 'completed_phases':phases}), flush=True)

        self.assertEqual(len(starts), 5)
        self.assertEqual(phases, ['main_terminal','checker_terminal','coverage_terminal'])
        replay = asyncio.run(admit(batch, [(3,'source fixture','user',text)], held=True))
        self.assertEqual(replay, [source])
        self.assertIsNone(worker._dispatch('next'))
        with connect() as db:
            versions = db.execute(f"""SELECT version,payload::jsonb FROM {schema}.memory_thought_versions
                WHERE thought_id=%s ORDER BY version""",(thought,)).fetchall()
            self.assertEqual([version for version, _ in versions], [1,2])
            card = versions[1][1]
            quote, previous = card['bases']
            self.assertEqual((quote['event_id'],quote['meaning'],quote['span']),
                             (source,text,{'start':0,'end':len(text)}))
            self.assertEqual((previous['thought_id'],previous['version']), (thought,1))
            rows = db.execute(f"""SELECT u.event_id,u.prior_version,u.version,j.status,j.lease_token
                 FROM {schema}.memory_current_capture_updates u
                 JOIN {schema}.memory_capture_jobs j ON j.event_id=u.event_id""").fetchall()
            self.assertEqual(rows, [(source,1,2,'completed',None)])
            self.assertEqual(db.execute(f'SELECT count(*) FROM {schema}.memory_capture_slots WHERE batch_id IS NOT NULL').fetchone(),(0,))
        print(json.dumps(dict(terminal='completed',thought=thought,versions=[1,2],bases=card['bases'],
                              publication_count=1, slots=0, replay_same_source=True)),flush=True)


if __name__ == '__main__':
    socket = Path(os.environ['PG75_APPROVED_APP_SOCKET'])
    if not socket.is_socket() or not Path(os.environ['PG75_APPROVED_APP_WORKDIR']).is_absolute():
        raise SystemExit('approved App Server Unix relay required')
    if (PACKAGE/'REVISION').read_text().strip() != os.environ['PG75_RELEASE_SOURCE']:
        raise SystemExit('wrong packaged candidate')
    marker = Path(os.environ['PG75_ATTEMPT_MARKER'])
    with marker.open('x'):
        pass
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(NativeCorrection)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() and not result.skipped else 1)
