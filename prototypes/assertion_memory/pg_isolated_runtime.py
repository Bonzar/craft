"""Explicit isolated startup through the portable executable, with the PG72 seal."""
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
import importlib
import os
from pathlib import Path
import re
import sys

from starlette.applications import Starlette
import uvicorn

from .browser_api.auth import OwnerStore
from .browser_api.existing_owner_store import ExistingOwnerStore
from .browser_listener import browser_listener
from .pg_sealed_profile import PACKAGE
from .pg_source_scheduler_review import SourceScheduler
from .pg_stock_intake_review import ProtectedPGAttributedReview, _sql, make_bound_review
from .pg_sites_ingress import make_pg_sites
from .pg_visual_queue_review import PGSourceOnlyReview, review_browser_app


@dataclass(frozen=True)
class IsolatedPGSettings:
    state: Path
    origin: str
    browser_port: int
    private_port: int
    identity: tuple
    schema: str
    connections: dict
    session: str
    scope: str
    fingerprint: str
    mode: str
    model: dict
    background: bool = False
    browser_service_host: str | None = None
    additional_scopes: tuple[tuple[str,str], ...] = ()

    sites_tokens: tuple[str,str] | None = field(default=None,repr=False)

    @property
    def scopes(self):
        return ((self.session,self.scope),*self.additional_scopes)

    @classmethod
    def from_verified(cls, value, state, origin, ports, identity, schema, connections, *, admitted=False, attested_browser_host=None, sites_tokens=None):
        if (value['stage'] != 'test' or (attested_browser_host is None and origin != 'https://visual.test')
                or {'private_operations', 'private_token_file'} & value.keys()
                or ('hosted_sites' in value) != (sites_tokens is not None)
                or (sites_tokens is not None and (not admitted or attested_browser_host is None))
                or ('browser_service_host' in value and attested_browser_host is None)):
            raise ValueError('isolated PostgreSQL requires a private loopback TEST fixture')
        lane = value['pg_isolated_scope']
        if type(lane) is not dict:
            raise ValueError('explicit PostgreSQL lane required')
        lane = dict(lane)
        extra = lane.pop('additional_scopes', [])
        if (type(extra) is not list or len(extra)>511
                or any(type(pair) is not list or len(pair)!=2 or
                       any(type(name) is not str or not name.strip() or len(name)>200 or not name.isprintable()
                           for name in pair) for pair in extra)
                or extra and (attested_browser_host is None or lane.get('mode')!='scoped_update')):
            raise ValueError('explicit attested PostgreSQL scopes required')
        additional = tuple(map(tuple,extra))
        if len(set(additional))!=len(additional) or (lane.get('session'),lane.get('scope')) in additional:
            raise ValueError('duplicate PostgreSQL scope')
        fields = {'session','scope','fingerprint','mode'}
        if (type(lane) is not dict or fields != set(lane)-{'background'}
                or not all(isinstance(lane[k], str) and 0 < len(lane[k]) <= 200
                           and lane[k].isprintable() for k in fields)
                or not re.fullmatch('[a-f0-9]{64}', lane['fingerprint'])
                or lane['mode'] not in ('legacy_pair', 'variable_held', 'scoped_update')
                or (lane['mode']=='scoped_update' and
                    (not admitted or 'scoped_update' not in connections or lane.get('background',False)))
                or ('background' in lane and (not admitted or type(lane['background']) is not bool))):
            raise ValueError('expected one protected synthetic lane')
        model = value['service']
        if model != {'provider': 'none'}:
            keys = {'provider', 'capture_app_server_socket', 'capture_app_server_workdir'}
            if (set(model) != keys or model['provider'] != 'codex'
                    or not all(isinstance(model[k], str) and model[k].startswith('/') for k in keys - {'provider'})):
                raise ValueError('expected explicit isolated App Server binding')
        if sites_tokens is not None and lane['mode'] != 'scoped_update':
            raise ValueError('hosted Sites requires attested PostgreSQL scoped UPDATE')
        if lane['mode']=='scoped_update' and model.get('provider')!='codex':
            raise ValueError('scoped UPDATE requires the approved native App Server binding')
        return cls(state, origin, *ports, identity, schema, connections, model=model,
                   browser_service_host=attested_browser_host, additional_scopes=additional,
                   sites_tokens=sites_tokens, **lane)


def external_cycle_factory(socket,workdir,*,stats=None,turn_timeout=120):
    from .turn_source.external_cycle import external_capture_cycle

    def cycle():
        counters = stats if stats is not None else {'turn_ids': {}, 'operations': [], 'tool_results': []}
        return external_capture_cycle(socket,workdir,counters,turn_timeout=turn_timeout)

    return cycle


def serve(settings, *, fixture_cycle=None, fixture_model=None):
    from .portable_runtime import exclusive_instance
    from .turn_source.external_cycle import ExternalSemanticModel

    if (fixture_cycle is not None or fixture_model is not None) and settings.model != {'provider': 'none'}:
        raise ValueError('test cycle requires the provider-free isolated profile')
    cycle = fixture_cycle
    if settings.mode == 'legacy_pair' and cycle is None:
        if settings.model['provider'] != 'codex':
            raise ValueError('legacy pair requires a bound isolated model')
        cycle = external_cycle_factory(settings.model['capture_app_server_socket'],
                                       settings.model['capture_app_server_workdir'])
    pg = settings.connections
    scheduler = None
    background = None
    scoped_queries = None
    failed = False

    def fail():
        nonlocal failed
        failed = True
        server.should_exit = True

    if settings.background:
        model = fixture_model
        if model is None:
            if settings.model['provider'] != 'codex':
                raise ValueError('resident PostgreSQL workers require a bound isolated model')
            model = ExternalSemanticModel(settings.model['capture_app_server_socket'],
                                          settings.model['capture_app_server_workdir'],120)
        from .pg_background_runtime import BackgroundScheduler
        background = BackgroundScheduler(pg,settings.schema,settings.session,settings.scope,model,fail)
    if settings.mode == 'legacy_pair':
        for routine in ('claim_current_attributed_group(text,int)',
                        'commit_current_attributed_group(text,text,jsonb,int)',
                        'block_current_attributed_group(text,text,text[],text)'):
            if _sql(pg['capture'], "SELECT has_function_privilege(to_regprocedure(%s),'EXECUTE')",
                    (f'{settings.schema}.{routine}',)) != (True,):
                raise ValueError('isolated worker routine is unavailable: ' + routine)
        scheduler = SourceScheduler((ProtectedPGAttributedReview(
            settings.schema, pg['capture'], cycle, settings.session, settings.scope),))

    if settings.mode=='scoped_update':
        from .pg_scoped_update_review_worker import ScopedUpdateReviewWorker
        from .turn_source.external_cycle import scoped_update_inference
        if fixture_cycle is not None or fixture_model is not None:
            raise ValueError('test provider cannot enter signed scoped UPDATE startup')
        model,main,checker=scoped_update_inference(settings.model['capture_app_server_socket'],
                                                  settings.model['capture_app_server_workdir'])
        hosted = settings.browser_service_host is not None
        new_cycle = new_main = None
        if hosted:
            new_cycle = external_cycle_factory(settings.model['capture_app_server_socket'],
                                               settings.model['capture_app_server_workdir'])
            def new_main(catalog, draft):
                with new_cycle() as active:
                    return active._generator._sealed_assertion_propose(catalog,draft)
            from .pg_background_runtime import ScopedQueryScheduler
            scoped_queries = ScopedQueryScheduler(pg,settings.schema,settings.scopes,model,fail)
        scheduler=SourceScheduler(tuple(ScopedUpdateReviewWorker(
            settings.schema,pg['capture'],pg['scoped_update'],session,scope,
            settings.identity[1],model,main,checker,new_cycle,new_main) for session,scope in settings.scopes))

    relay_path = PACKAGE / 'tools/assertion-memory-hosted-mcp'
    sys.path.insert(0, str(relay_path))
    try:
        relay = importlib.import_module('vm_relay')
    finally:
        sys.path.pop(0)
    if Path(relay.__file__).resolve() != relay_path / 'vm_relay.py':
        raise ValueError('isolated runtime requires the sealed stock relay')
    machine = make_bound_review(relay, stage='test', schema=settings.schema, issuer=pg['capture_issuer'],
                                exact_scope=frozenset(settings.scopes), identity=settings.identity,
                                machine_resolver=lambda: (settings.fingerprint,),
                                variable_held=settings.mode in ('variable_held','scoped_update'),
                                query_issuer=pg['query_issuer'] if scoped_queries else None,
                                primary_query_scope=settings.scopes[0])
    reader = PGSourceOnlyReview(pg['visual'], settings.schema, stage='test', scope=settings.scope,
                               session_id=settings.session, identity=settings.identity, additional_scopes=settings.additional_scopes)
    sites = None
    if settings.sites_tokens is not None:
        if not scoped_queries:
            raise ValueError('hosted Sites requires the resident PostgreSQL query scheduler')
        sites = make_pg_sites(relay, reader, pg['query_issuer'], settings.sites_tokens, settings.fingerprint,
                             capture_issuer=pg['capture_issuer'],wake=scheduler.activity.set)
    password = os.environ.pop('ASSERTION_RUNTIME_OWNER_PASSWORD', None)

    def worker_exited(task):
        if not scheduler.stop.is_set() or task.cancelled() or task.exception() is not None:
            fail()

    with exclusive_instance(settings.state):
        owner_path = settings.state / 'graph-state'
        owner_file = owner_path / 'viewer.sqlite3'
        if owner_file.exists() or owner_file.is_symlink():
            if password is not None and settings.browser_service_host is None:
                raise ValueError('isolated owner enrollment is only allowed on first start')
            owner = ExistingOwnerStore(owner_path)
        else:
            if not isinstance(password, str) or not 12 <= len(password) <= 4096:
                raise ValueError('isolated owner enrollment credential required')
            owner = OwnerStore(owner_path, password)
        browser = review_browser_app(reader, owner, settings.origin, pg['owner'])
        if sites is not None:
            from .sites_browser_lane import attach_hosted_sites
            browser = attach_hosted_sites(browser, sites, 'test')

        @asynccontextmanager
        async def lifespan(_):
            async with AsyncExitStack() as stack:
                if scheduler is not None:
                    worker = await stack.enter_async_context(scheduler.lifespan())
                    worker.add_done_callback(worker_exited)
                if background is not None:
                    await stack.enter_async_context(background.lifespan())
                if scoped_queries is not None:
                    await stack.enter_async_context(scoped_queries.lifespan())
                await stack.enter_async_context(browser_listener(browser, settings.browser_port, on_failure=fail,
                                                               service_host=settings.browser_service_host))
                yield

        lifecycle = Starlette(lifespan=lifespan)

        async def app(scope, receive, send):
            handler = lifecycle if scope['type'] == 'lifespan' else machine
            await handler(scope, receive, send)

        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=settings.private_port,
                                              lifespan='on', access_log=False, proxy_headers=False))
        server.run()
    if failed or not server.started:
        raise RuntimeError('isolated PostgreSQL runtime failed')
