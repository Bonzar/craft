"""Opt-in red contract for the missing scoped PG74 UPDATE dispatch."""
import asyncio
from contextlib import nullcontext
from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import psycopg

from pg72_runtime_regression import ScriptedCapture, fixture
from prototypes.assertion_memory.capture_batch import run_next
from prototypes.assertion_memory.pg_sealed_profile import PACKAGE
from prototypes.assertion_memory.pg_stock_intake_review import ProtectedPGAttributedReview, make_bound_review


def frozen_candidates(observer, schema, batch, session, scope):
    """Fixture-only observer of the existing private source/head fence."""
    statement=psycopg.sql.SQL("""
        SELECT frozen.event, frozen.prior
        FROM {schema}.memory_capture_batches incoming
        JOIN {schema}.memory_capture_batch_members member ON member.batch_id=incoming.batch_id
        JOIN {schema}.memory_raw_events source ON source.id=member.event_id
        JOIN {schema}.memory_raw_events original ON (original.session_id,original.scope)=(source.session_id,source.scope)
        JOIN {schema}.memory_private_capture_thoughts anchor ON anchor.event_id=original.id AND anchor.version=1
        CROSS JOIN LATERAL {schema}.freeze_current_update(incoming.batch_id,anchor.thought_id) frozen
        WHERE incoming.batch_id=%s AND (source.session_id,source.scope)=(%s,%s)
        ORDER BY anchor.thought_id
    """).format(schema=psycopg.sql.Identifier(schema))
    with observer.transaction(force_rollback=True):
        return [(event,json.loads(prior))
                for event,prior in observer.execute(statement,(batch,session,scope)).fetchall()]


class ScopedUpdateContract(unittest.TestCase):
    exercise_scope = None
    migration = 74
    database = 'assertion_pg73_sol_fixture'
    corrections = ('The kettle is red.','The kettle is blue.')

    @unittest.skipUnless(os.environ.get('ASSERTION_PG74_UPDATE_FIXTURE'), 'requires disposable PG74 fixture')
    def test_authenticated_corrections_reach_scoped_dispatch_and_version_the_same_thought(self):
        socket = Path(os.environ['ASSERTION_PG74_UPDATE_FIXTURE']).resolve(strict=True)
        self.assertTrue((socket/'.s.PGSQL.5432').is_socket())
        schema = 'pg72_data_test'
        database = self.database

        def connect(role='postgres'):
            return psycopg.connect(host=str(socket), dbname=database, port=5432,
                                   user=role, autocommit=True, connect_timeout=3,
                                   options='-c statement_timeout=8000')

        with connect() as observer:
            self.assertEqual(observer.execute(f"""SELECT current_database(),inet_server_addr() IS NULL,
                (SELECT max(version) FROM {schema}.memory_base_pg_migrations),
                (SELECT count(*) FROM {schema}.memory_raw_events)""").fetchone(),(database,True,self.migration,0))
        with patch.dict(os.environ,{'ASSERTION_PG72_FIXTURE_RUN':'update-contract'}):
            lane = fixture('legacy_pair')
        relay_path = PACKAGE/'tools/assertion-memory-hosted-mcp'
        with patch.object(sys,'path',[str(relay_path),*sys.path]):
            relay = importlib.import_module('vm_relay')
        self.assertEqual(Path(relay.__file__).resolve(),relay_path/'vm_relay.py')
        fingerprint = sha256(lane['bearer'].encode()).hexdigest()
        identity = ('assertion-memory-v9.2.23',sha256(b'pg74-scoped-update-contract').hexdigest())
        scope = (lane['session'],lane['scope'])

        def worker(cycle):
            return ProtectedPGAttributedReview(schema,lambda:connect('pg72_capture_test'),cycle,*scope)

        async def admit(key, entries, *, held, expected_ack=None, selected=lane, approved=None, context=None):
            selected_scope = (selected['session'],selected['scope'])
            app = make_bound_review(relay,stage='test',schema=schema,
                issuer=lambda:connect('pg72_capture_issuer_test'),exact_scope=approved or scope,
                identity=identity,machine_resolver=lambda:(fingerprint,),variable_held=held)
            messages = [dict(session_id=selected_scope[0],scope=selected_scope[1],message_id=f'correction-contract-{i}',
                    actor_id=actor,role=role,text=text,source='capture://isolated/'+role,position=i,timezone='UTC',
                    source_message_at=f'2035-04-02T00:00:0{i}+00:00',
                    delivery=dict(stream_id=selected['stream'],epoch=selected['epoch'],seq=i))
                 for i,actor,role,text in entries]
            if context is not None:
                messages[0]['source_context'] = context
            async with AsyncClient(transport=ASGITransport(app=app),base_url='http://fixture.invalid',
                                   headers={'Authorization':'Bearer '+lane['bearer']}) as client:
                async def send(operation, arguments, **extra):
                    response=await client.post('/memory-api-test',json=dict(request_id=str(uuid4()),
                        operation=operation,arguments=arguments,**extra))
                    response.raise_for_status()
                    return response.json()
                catalog=await send('catalog',{})
                expected={field:catalog[field] for field in ('release','generation','catalog_sha256')}
                result=await send('memory_capture_batch',dict(batch_id=key,messages=messages),expected=expected)
                self.assertEqual([row['delivery']['acked_through'] for row in result['result']['receipts']],
                                 [row[0] for row in entries] if expected_ack is None else expected_ack)
                return [row['event']['id'] for row in result['result']['receipts']]

        if os.environ.get('ASSERTION_PACKAGED_NATIVE_MIXED') == '1':
            self.verify_native_mixed(connect, schema, scope, admit)
            return

        if os.environ.get('ASSERTION_PACKAGED_NATIVE_GROUP') == '1':
            self.verify_native_group(connect, schema, scope, admit)
            return

        if os.environ.get('ASSERTION_PACKAGED_SITES_CAPTURE') == '1':
            asyncio.run(self.verify_sites_capture_readback(connect,schema,scope,identity,relay,fingerprint))
            return
        seed=sha256(b'pg74-update-contract-seed').hexdigest()
        [origin,_]=asyncio.run(admit(seed,[
            (1,'source fixture','user','The kettle is green.\nThe stool is blue.'),
            (2,'assistant:fixture','assistant','The stool is blue.')],held=False))
        self.assertTrue(run_next(None,None,lambda:False,
                                 _private_pg_review=worker(lambda:nullcontext(ScriptedCapture()))))
        with connect() as observer:
            thought,=observer.execute(f"""SELECT thought_id FROM {schema}.memory_private_capture_thoughts
                     WHERE event_id=%s AND version=1""",(origin,)).fetchone()
        if os.environ.get('ASSERTION_PACKAGED_SCOPED_QUERY') == '1' or os.environ.get('ASSERTION_PACKAGED_PG_SITES') == '1':
            asyncio.run(self.verify_scoped_query(connect, schema, scope, identity, relay, lane, fingerprint))
            return
        corrections = self.corrections
        inputs=[]
        for i,text in enumerate(corrections,3):
            key=sha256(f'pg74-update-contract-correction-{i}'.encode()).hexdigest()
            [event]=asyncio.run(admit(key,[(i,'source fixture','user',text)],held=True))
            inputs.append((key,event))

        with connect() as observer:
            for (key,event),text in zip(inputs,corrections,strict=True):
                [(source,head)]=frozen_candidates(observer,schema,key,*scope)
                self.assertEqual((source['id'],source['prompt']), (event,text))
                self.assertEqual((head['id'],head['version'],head['origin']['event_id']),(thought,1,origin))
                self.assertFalse(frozen_candidates(observer,schema,key,'foreign-session',scope[1]))
                self.assertFalse(frozen_candidates(observer,schema,key,scope[0],'foreign-scope'))

        # Neither a candidate nor the established capture login authorizes
        # promotion of a held receipt to a processing lease.
        with connect('pg72_capture_test') as capture:
            denied=[capture.execute(f'SELECT * FROM {schema}.claim_current_update(%s,%s)',
                                    (key,thought)).fetchone() for key,_ in inputs]
        self.assertEqual(denied,[None,None])
        with connect() as observer:
            self.assertEqual(observer.execute(f"""SELECT status,attempts,lease_token
                FROM {schema}.memory_capture_jobs WHERE event_id=ANY(%s) ORDER BY event_id""",
                ([event for _,event in inputs],)).fetchall(),[('waiting_origin',0,None)]*len(inputs))
            self.assertEqual(observer.execute(f"SELECT count(*) FROM {schema}.memory_current_capture_updates"
                                              ).fetchone(),(0,))
            self.assertEqual(observer.execute(f"""SELECT count(*) FROM {schema}.memory_capture_slots
                WHERE batch_id=ANY(%s)""",([key for key,_ in inputs],)).fetchone(),(0,))
        if os.environ.get('ASSERTION_PG74_UPDATE_BOUNDARY_ONLY')=='1':
            print('PG74 held fence: exact source and pinned head verified, foreign scope/session denied, no lease or write')
            return

        if self.exercise_scope is not None:
            self.exercise_scope(connect,schema,scope,thought,inputs,corrections,admit)
            if self.migration >= 77:
                # This fixture expects its batch to be the earliest runnable one.
                self.verify_native_group(connect, schema, scope, admit, first=5)
            if self.migration >= 76:
                first = 7 if self.migration >= 77 else 5
                self.verify_context_readback(connect, schema, scope, identity, admit, first=first)
            return

        # This stock worker can only consume an already-routable attributed pair.
        # Future implementation must drive this fixture through its admitted scoped
        # composition, while retaining the same authenticated intake and DB oracle.
        def no_unapproved_provider():
            raise AssertionError('future UPDATE route must inject its deterministic checked-Main wire')
        dispatched=run_next(None,None,lambda:False,_private_pg_review=worker(no_unapproved_provider))
        with connect() as observer:
            states=observer.execute(f"""SELECT j.event_id,j.status,j.attempts FROM {schema}.memory_capture_jobs j
                    WHERE j.event_id=ANY(%s) ORDER BY array_position(%s::text[],j.event_id)""",
                    ([event for _,event in inputs],[event for _,event in inputs])).fetchall()
            versions=observer.execute(f"""SELECT version,payload::jsonb FROM {schema}.memory_thought_versions
                    WHERE thought_id=%s ORDER BY version""",(thought,)).fetchall()
        acquired=[row[1:] for row in states]
        self.assertTrue(dispatched, f'No scoped UPDATE dispatch: states={acquired}, head_versions={[v for v,_ in versions]}')
        self.assertEqual(acquired,[('completed',1),('completed',1)])
        self.assertEqual([v for v,_ in versions],[1,2,3])
        for (version,card),(_,event),text in zip(versions[1:],inputs,corrections,strict=True):
            quote,prior=card['bases']
            self.assertEqual((card['text'],quote['event_id'],quote['meaning']), (text,event,text))
            self.assertEqual(quote['span'],{'start':0,'end':len(text)})
            self.assertEqual((prior['thought_id'],prior['version']), (thought,version-1))

    def verify_native_mixed(self, connect, schema, scope, admit):
        from prototypes.assertion_memory.pg_scoped_update_review_worker import ScopedUpdateReviewWorker
        mixed_text = 'The kettle is green.'
        single_text = 'The stool is blue.'

        class MixedCycle:
            def construct(self, envelope):
                records, = json.loads(envelope.payload)['slots'].values()
                roles = [record['origin']['role'] for record in records]
                if roles == ['user', 'assistant']:
                    thoughts = [dict(text=mixed_text, question=None, support_fragments=[0]),
                                dict(text=mixed_text, question=None, support_fragments=[1,0])]
                else:
                    if roles != ['user']:
                        raise AssertionError(roles)
                    thoughts = [dict(text=single_text, question=None, support_fragments=[0])]
                return dict(thoughts=thoughts, needs_detail=None)

            def verify(self, *_args, **_kwargs):
                return ()

            def source_coverage(self, *_args):
                return []

        def main(catalog, _draft):
            return dict(action='new', candidate=None, causes=[row[0] for row in catalog._source])
        first = sha256(b'pg77-native-mixed').hexdigest()
        second = sha256(b'pg77-native-single').hexdigest()
        events = asyncio.run(admit(first, [(1,'source fixture','user',mixed_text),
                                           (2,'assistant:fixture','assistant',mixed_text)], held=True))
        events += asyncio.run(admit(second, [(3,'source fixture','user',single_text)], held=True))
        worker = ScopedUpdateReviewWorker(schema, lambda:connect('pg72_capture_test'),
            lambda:connect('pg74_scoped_worker_fixture_test'), *scope,'1'*64,None,None,
            lambda _:dict(verdict={'decision':'yes'}),lambda:nullcontext(MixedCycle()),main)
        results = [worker.step(lambda:False) for _ in range(2)]
        with connect() as db:
            states = db.execute(f'SELECT batch_id,state,error_code FROM {schema}.memory_capture_batches').fetchall()
            self.assertEqual(results,[True,True], states)
            self.assertEqual({(batch,state) for batch,state,_ in states},{(first,'completed'),(second,'completed')})
            rows = db.execute(f"""SELECT e.id,e.actor,e.metadata::jsonb->>'role',v.payload::jsonb
                FROM {schema}.memory_raw_events e JOIN {schema}.memory_private_capture_thoughts p ON p.event_id=e.id
                JOIN {schema}.memory_thought_versions v ON (v.thought_id,v.version)=(p.thought_id,p.version)
                JOIN {schema}.memory_source_order o ON o.event_id=e.id ORDER BY o.intake_ordinal""").fetchall()
            self.assertEqual([row[:3] for row in rows],list(zip(events,
                ['source fixture','assistant:fixture','source fixture'],['user','assistant','user'],strict=True)))
            for row,quotes in zip(rows,[[events[0]],[events[1],events[0]],[events[2]]],strict=True):
                self.assertEqual([q['event_id'] for q in row[3]['bases']], quotes)
                self.assertEqual([q['meaning'] for q in row[3]['bases']], [row[3]['text']]*len(quotes))
            self.assertEqual(db.execute(f'SELECT count(*) FROM {schema}.memory_capture_slots WHERE batch_id IS NOT NULL').fetchone(),(0,))
        self.assertFalse(worker.step(lambda:False))
        print('PG77 mixed + singleton: ordered actor roles, exact corroboration, one version per admitted event, no occupied slots.')

    def verify_native_group(self, connect, schema, scope, admit, *, first=1):
        from pg72_background_regression import ScriptedSources
        from prototypes.assertion_memory.pg_scoped_update_review_worker import ScopedUpdateReviewWorker

        class NativeSources(ScriptedSources):
            def construct(self, envelope):
                records, = json.loads(envelope.payload)['slots'].values()
                self.records = records
                return dict(thoughts=[dict(text='The kettle is green.',question=None,support_fragments=[0]),
                                      dict(text='The stool is blue.',question=None,support_fragments=[1])],
                            needs_detail=None)

        key = sha256(b'pg77-native-group').hexdigest()
        entries = [(first,'source fixture','user','The kettle is green.'),
                   (first+1,'source fixture','user','The stool is blue.')]
        context = {'image_caption':'Synthetic caption kept outside the transcript.'}
        ids = asyncio.run(admit(key, entries, held=True, context=context))
        def connect_capture():
            return connect('pg72_capture_test')

        def sql(observer, statement, values=()):
            return observer.execute(statement, values).fetchall()
        with connect() as db:
            roles = sql(db, "SELECT has_function_privilege('pg72_query_test',%s,'EXECUTE')",
                        (f'{schema}.claim_native_attributed_group(text,text,int)',))
            self.assertEqual(roles, [(False,)])
            with connect_capture() as capture:
                self.assertEqual(sql(capture, f'SELECT * FROM {schema}.claim_native_attributed_group(%s,%s,120)',
                                     (scope[0], 'foreign-scope')), [])
            with db.transaction():
                db.execute(f'SELECT event_id FROM {schema}.memory_capture_jobs WHERE event_id=%s FOR UPDATE', (ids[0],))
                # A blocked member must not let a concurrent claim partially transition the others.
                with connect_capture() as capture:
                    capture.execute("SET lock_timeout='200ms'")
                    self.assertEqual(sql(capture, f'SELECT * FROM {schema}.claim_native_attributed_group(%s,%s,120)', scope), [])
            self.assertEqual(sql(db, f'SELECT status,attempts FROM {schema}.memory_capture_jobs WHERE event_id=ANY(%s) ORDER BY event_id', (ids,)),
                             [('waiting_origin',0),('waiting_origin',0)])
        cycle = NativeSources()
        worker = ScopedUpdateReviewWorker(schema,connect_capture,lambda:connect('pg74_scoped_worker_fixture_test'),
            *scope,'1'*64,None,None,lambda _:dict(verdict={'decision':'yes'}),
            lambda:nullcontext(cycle),lambda *_:dict(action='new',candidate=None,causes=[0]))
        worked = worker.step(lambda:False)
        with connect() as db:
            self.assertTrue(worked, sql(db, f'SELECT state,error_code FROM {schema}.memory_capture_batches'))

        self.assertFalse(worker.step(lambda:False))
        with connect() as db:
            self.assertEqual(sql(db, f'SELECT state FROM {schema}.memory_capture_batches WHERE batch_id=%s', (key,)),
                             [('completed',)])
            cards = sql(db, f'''SELECT p.event_id,v.version,v.payload::jsonb
                FROM {schema}.memory_private_capture_thoughts p JOIN {schema}.memory_thought_versions v
                ON (v.thought_id,v.version)=(p.thought_id,p.version) WHERE p.event_id=ANY(%s)''', (ids,))
            self.assertEqual(len(cards),2)
            by_event = {event:(version,card) for event,version,card in cards}
            for index,(event,entry) in enumerate(zip(ids,entries,strict=True)):
                version,card = by_event[event]
                self.assertEqual((version,card['bases'][0]['event_id'],card['bases'][0]['meaning']),
                                 (1,event,entry[3]))
                self.assertEqual(card['origin'].get('source_context'), context if index == 0 else None)
                self.assertEqual(card['origin']['source_message_at'],f'2035-04-02T00:00:0{entry[0]}.000000+00:00')
            self.assertEqual(sql(db, f'SELECT count(*) FROM {schema}.memory_capture_slots WHERE batch_id IS NOT NULL'), [(0,)])
            self.assertEqual(sql(db, f"SELECT metadata::jsonb->'source_context' FROM {schema}.memory_raw_events WHERE id=%s",
                                 (ids[0],)), [(context,)])
        print('PG77 native case: two members claimed and published together, foreign scope denied, slots released.')

    async def verify_sites_capture_readback(self, connect, schema, scope, identity, relay, fingerprint):
        from starlette.responses import PlainTextResponse
        from prototypes.assertion_memory.pg_current_group_worker import run_group
        from prototypes.assertion_memory.pg_sites_ingress import make_pg_sites
        from prototypes.assertion_memory.pg_visual_queue_review import PGSourceOnlyReview
        from prototypes.assertion_memory.sites_browser_lane import attach_hosted_sites

        read, effects = '1'*64, '2'*64
        selector = sha256(('base-machine-grant-v1:test:'+sha256(effects.encode()).hexdigest()).encode()).hexdigest()
        sid,scope_key = scope
        actor,source,epoch = 'source fixture','capture://isolated/user','sites-fixture'
        text = 'The synthetic gate is open.'
        with connect() as db:
            stream, = db.execute("SELECT 'sites-'||encode(sha256(convert_to(jsonb_build_array(%s::text,%s::text,%s::text)::text,'UTF8')),'hex')",
                                 (selector,sid,scope_key)).fetchone()
            db.execute(f'INSERT INTO {schema}.memory_ingest_streams(stream_id,producer_id,session_id,epoch) VALUES (%s,%s,%s,%s)',
                       (stream,'base-sites-internal',sid,epoch))
            db.execute(f"INSERT INTO {schema}.memory_ingest_principal_grants VALUES ('test',%s,%s,%s,%s,%s,true)",
                       (selector,'base-sites-internal',sid,stream,epoch))
            db.execute(f'INSERT INTO {schema}.memory_review_single_lane VALUES (%s,%s,%s)',(selector,sid,scope_key))
            db.execute(f"INSERT INTO {schema}.memory_private_attribution_grants VALUES ('test',%s,%s,%s,'user',%s,%s,true)",
                       (selector,stream,epoch,actor,source))
            db.execute(f"INSERT INTO {schema}.memory_scoped_query_grants VALUES (%s,'test',%s,%s,true)",
                       (selector,sid,scope_key))
            foreign='event-'+'f'*64
            db.execute(f'INSERT INTO {schema}.memory_raw_events VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                       (foreign,sid,'outside','Foreign text.',actor,source,'foreign-scope','2035-01-01T00:00:00+00:00','{}'))

        reader = PGSourceOnlyReview(lambda:connect('pg72_visual_test'),schema,stage='test',
                                   scope=scope_key,session_id=sid,identity=identity)
        wakes = []
        private = make_pg_sites(relay,reader,lambda:connect('pg72_query_issuer_test'),(read,effects),fingerprint,
                                capture_issuer=lambda:connect('pg72_capture_issuer_test'),wake=lambda:wakes.append(True))
        app = attach_hosted_sites(PlainTextResponse('owner browser',status_code=404),private,'test')
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://fixture.invalid') as client:
            async def send(part, operation, arguments, **extra):
                route,token = ('tools',read) if part=='read' else ('effects',effects)
                return await client.post('/memory-mcp-test-'+route,
                    headers={'x-memory-mcp-test-'+part+'-auth':'Bearer '+token},
                    json=dict(request_id=str(uuid4()),operation=operation,arguments=arguments,**extra))
            catalogs = {part:(await send(part,'catalog',{})).json() for part in ('read','effects')}
            pins = {part:{key:doc[key] for key in ('release','generation','catalog_sha256')} for part,doc in catalogs.items()}
            args = dict(session_id=sid,scope=scope_key,message_id='sites-native-single',actor_id=actor,
                        role='user',text=text,source=source)
            self.assertEqual((await send('read','memory_capture_message',args,expected=pins['read'])).status_code,400)
            self.assertGreaterEqual((await send('effects','memory_capture_message',args|{'scope':'foreign-scope'},
                                               expected=pins['effects'])).status_code,400)
            stored = await send('effects','memory_capture_message',args,expected=pins['effects'])
            stored.raise_for_status()
            event = stored.json()['result']['event']
            self.assertNotIn('source_message_at',event['metadata'])
            self.assertFalse(stored.json()['result']['replayed'])
            repeated = (await send('effects','memory_capture_message',args,expected=pins['effects'])).json()['result']
            self.assertEqual(repeated['event']['id'],event['id'])
            self.assertTrue(repeated['replayed'])
            self.assertGreaterEqual((await send('effects','memory_capture_message',args|{'text':'mutated'},
                                               expected=pins['effects'])).status_code,400)
            ignored = await send('effects','memory_process',{},expected=pins['effects'])
            self.assertTrue(ignored.json()['result']['resident_worker'])
            self.assertTrue(wakes)
            source_reply = await send('read','memory_source',dict(record_id=event['id'],start=0,end=len(text)),expected=pins['read'])
            source_reply.raise_for_status()
            self.assertEqual(source_reply.json()['result']['span']['text'],text)
            self.assertGreaterEqual((await send('read','memory_source',dict(record_id=foreign),
                                               expected=pins['read'])).status_code,400)

            class SeedCycle:
                def construct(self, _envelope):
                    return dict(thoughts=[dict(text=text,question=None,support_fragments=[0])],needs_detail=None)

                def verify(self, *_args, **_kwargs):
                    return ()

                def source_coverage(self, *_args):
                    return []

            cycle = lambda:nullcontext(SeedCycle())
            main = lambda *_:dict(action='new',candidate=None,causes=[0])
            checker = lambda _:dict(verdict={'decision':'yes'})
            live_socket = os.environ.get('ASSERTION_PG_SITES_CAPTURE_LIVE')
            if live_socket:
                from prototypes.assertion_memory.pg_isolated_runtime import external_cycle_factory
                from prototypes.assertion_memory.turn_source.external_cycle import scoped_update_inference
                workdir = '/var/lib/craft-codex-base-test-empty'
                cycle=external_cycle_factory(live_socket,workdir)
                _,_,checker=scoped_update_inference(live_socket,workdir)
                def main(catalog,draft):
                    with cycle() as active:
                        return active._generator._sealed_assertion_propose(catalog,draft)
                with Path(os.environ['PG77_ATTEMPT_MARKER']).open('x') as marker:
                    marker.write(os.environ['PG77_RELEASE_SOURCE']+'\n')
            committed = await asyncio.to_thread(run_group,lambda:connect('pg72_capture_test'),schema,None,cycle,
                                                (main,checker),native_scope=scope)
            self.assertEqual(committed,'committed')
        with connect() as db:
            result, = db.execute(f'SELECT v.payload::jsonb FROM {schema}.memory_thought_versions v '
                                 f'JOIN {schema}.memory_private_capture_thoughts a USING(thought_id,version) '
                                 'WHERE a.event_id=%s',(event['id'],)).fetchone()
            quote, = result['bases']
            self.assertEqual((quote['event_id'],quote['span'],quote['meaning']),
                             (event['id'],dict(start=0,end=len(text)),text))
            self.assertEqual(db.execute(f'SELECT count(*) FROM {schema}.memory_capture_slots WHERE batch_id IS NOT NULL').fetchone(),(0,))
        print(json.dumps(dict(native_capture='completed',live_model=bool(live_socket),event=event['id'],quote=quote,
                              byte_exact_readback=True,foreign_denied=True,stable_replay=True,producer_clock_fabricated=False)))

    async def verify_scoped_query(self, connect, schema, scope, identity, relay, lane, fingerprint):
        from prototypes.assertion_memory.pg_background_runtime import BackgroundScheduler
        from prototypes.assertion_memory.pg_current_exact_query import run_exact_query

        sites = os.environ.get('ASSERTION_PACKAGED_PG_SITES') == '1'
        sql = psycopg.sql.SQL('INSERT INTO {}.memory_scoped_query_grants VALUES (%s,%s,%s,%s,true)')
        read_token, effects_token = '1'*64, '2'*64
        grant_fingerprint = sha256(effects_token.encode()).hexdigest() if sites else fingerprint
        selector = sha256(f'base-machine-grant-v1:test:{grant_fingerprint}'.encode()).hexdigest()
        with connect() as fixture_owner:
            fixture_owner.execute(sql.format(psycopg.sql.Identifier(schema)), (selector, 'test', *scope))
        if sites:
            from starlette.responses import PlainTextResponse
            from prototypes.assertion_memory.pg_sites_ingress import make_pg_sites
            from prototypes.assertion_memory.pg_visual_queue_review import PGSourceOnlyReview
            from prototypes.assertion_memory.sites_browser_lane import attach_hosted_sites

            reader = PGSourceOnlyReview(lambda:connect('pg72_visual_test'),schema,stage='test',
                                       scope=scope[1],session_id=scope[0],identity=identity)
            private = make_pg_sites(relay, reader, lambda:connect('pg72_query_issuer_test'),
                                    (read_token,effects_token), fingerprint,
                                    capture_issuer=lambda:connect('pg72_capture_issuer_test'),wake=lambda:None)
            app = attach_hosted_sites(PlainTextResponse('owner browser', status_code=404),private,'test')
        else:
            app = make_bound_review(relay, stage='test', schema=schema,
                issuer=lambda:connect('pg72_capture_issuer_test'), exact_scope=scope, identity=identity,
                machine_resolver=lambda:(fingerprint,), variable_held=True,
                query_issuer=lambda:connect('pg72_query_issuer_test'))
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://fixture.invalid') as client:
            async def send(operation, arguments, *, path=None, headers=None, **extra):
                default_path = '/memory-mcp-test-effects' if sites else '/memory-api-test'
                default_headers = ({'x-memory-mcp-test-effects-auth':'Bearer '+effects_token} if sites
                                   else {'Authorization':'Bearer '+lane['bearer']})
                return await client.post(path or default_path, headers=default_headers if headers is None else headers,
                    json=dict(request_id=str(uuid4()), operation=operation, arguments=arguments, **extra))
            if sites:
                read_path = '/memory-mcp-test-tools'
                read_headers = {'x-memory-mcp-test-read-auth':'Bearer '+read_token}
                read_catalog = await send('catalog', {}, path=read_path, headers=read_headers)
                read_catalog.raise_for_status()
                self.assertEqual({tool['name'] for tool in read_catalog.json()['tools']}, {'memory_status','memory_source'})
                expected_read = {key:read_catalog.json()[key] for key in ('release','generation','catalog_sha256')}
                overview = await send('memory_status', {'scope':scope[1]}, path=read_path,
                                      headers=read_headers, expected=expected_read)
                overview.raise_for_status()
                self.assertEqual(overview.json()['result']['backend'], 'postgresql')
                self.assertEqual((await send('catalog', {}, headers={'Authorization':'Bearer '+effects_token})).status_code,401)
                self.assertEqual((await send('catalog', {}, headers={
                    'x-memory-mcp-test-effects-auth':'Bearer '+read_token})).status_code,401)
                self.assertEqual((await send('memory_query', {}, path=read_path, headers=read_headers,
                                             expected=expected_read)).status_code,400)
                self.assertEqual((await send('catalog', {}, path='/memory-api-test')).status_code,404)
            catalog = (await send('catalog', {})).json()
            expected = {key:catalog[key] for key in ('release','generation','catalog_sha256')}
            request = dict(query='What color is the kettle?', request_session_id=scope[0],
                           scope=scope[1], query_request_id='exact-scoped-query')
            denied = await send('memory_query', request | {'scope':'other'}, expected=expected)
            self.assertGreaterEqual(denied.status_code, 400)
            if sites:
                request = {k:v for k,v in request.items() if k not in ('scope', 'request_session_id')}
            queued = await send('memory_query', request, expected=expected)
            queued.raise_for_status()
            result = queued.json()['result']
            self.assertEqual(result['query_state'], 'queued')
            job = result['query_job_id']
            repeated = await send('memory_query', request, expected=expected)
            self.assertEqual(repeated.json()['result']['query_job_id'], job)

            def model(request):
                candidate, = [record['text'] for record in request.records if record.get('role') == 'candidate']
                return json.dumps(dict(verdict='ready' if candidate=='The kettle is green.' else 'build',
                                       text='Scoped candidate evaluated.', question=None))

            scheduler = BackgroundScheduler({'query':lambda:connect('pg72_query_test')}, schema,
                                             *scope, model, None)
            await asyncio.to_thread(scheduler.step, 'query', 'review_question_jobs', run_exact_query)
            final = await send('memory_query', dict(query_job_id=job), expected=expected)
            self.assertEqual(final.json()['result']['query_state'], 'completed')
            self.assertEqual(final.json()['result']['answer'], 'The kettle is green.')
            print('Hosted PG query: scope enforced, replay stable, worker completed, exact answer read back.')
            if sites:
                self.assertEqual({tool['name'] for tool in catalog['tools']},
                                 {'memory_query','memory_capture_message','memory_process'})
                quote, = final.json()['result']['thought']['bases']
                span = quote['span']
                self.assertEqual(quote['meaning'], 'The kettle is green.\nThe stool is blue.'[span['start']:span['end']])
                self.assertEqual(quote['meaning'], 'The kettle is green.\n')
                print('Sites PG: read/effects separated; native status and exact cited answer passed.')

    def verify_context_readback(self, connect, schema, scope, identity, admit, *, first):
        from prototypes.assertion_memory.pg_visual_queue_review import PGSourceOnlyReview

        with patch.dict(os.environ, {'ASSERTION_PG72_FIXTURE_RUN':'update-contract'}):
            primary, additional = fixture('legacy_pair'), fixture('extra_scope')
        second_scope = (additional['session'], additional['scope'])
        approved = frozenset((scope, second_scope))
        context = {'session_start': {'local_date':'2035-04-01', 'local_time':'09:04',
                                     'timezone':None},
                   'image_caption':'A drawing of an oak tree'}
        payloads = [(primary, first, 'The garden gate is open.'),
                    (additional, 1, 'The watering can is empty.')]
        cards = {}
        for lane, seq, body in payloads:
            batch = sha256(lane['session'].encode()).hexdigest()
            entries = [(seq, 'source fixture', 'user', body)]
            [event] = asyncio.run(admit(batch, entries, held=True, selected=lane, approved=approved,
                                       context=context if seq == 1 else None))
            self.assertEqual(asyncio.run(admit(batch, entries, held=True, selected=lane, approved=approved,
                                             context=context if seq == 1 else None)), [event])
            cards[event] = body
            with connect() as observer:
                prompt, metadata = observer.execute(f"""SELECT prompt,metadata::jsonb
                    FROM {schema}.memory_raw_events WHERE id=%s""", (event,)).fetchone()
                self.assertEqual(prompt, body)
                self.assertEqual(metadata.get('source_context'), context if seq == 1 else None)
                self.assertEqual(metadata['source_message_at'], f'2035-04-02T00:00:0{seq}.000000+00:00')

        reader = PGSourceOnlyReview(lambda:connect('pg72_visual_test'), schema, stage='test',
                                   scope=scope[1], session_id=scope[0], identity=identity,
                                   additional_scopes=(second_scope,))
        queue, = reader.snapshot(limit=50,offset=0)['queues']
        self.assertEqual({item['session_id'] for item in queue['items']}, {session for session, _ in approved})
        self.assertEqual({member['id']:member['text'] for item in queue['items']
                          for member in item['members']}, cards)
        self.assertTrue(all(item['status']=='waiting_origin' for item in queue['items']))
        print('PG76 context: two scoped receipts and stable replay; Visual reads both held source cards; caption stays outside transcript')


if __name__=='__main__':
    unittest.main()
