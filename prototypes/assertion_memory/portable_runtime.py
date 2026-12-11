"""Portable Base entry point: private MCP and owner Graph share one Base DB."""
from contextlib import contextmanager
from dataclasses import MISSING, dataclass, field, fields
import fcntl
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

from .http_server import create_http_app, load_token
from .mcp_server import ServiceConfig
from .queue_parallelism import DEFAULTS


def _distinct(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError('duplicate Base setting')
    return value


_MANAGED_CONNECTIONS = frozenset({'capture_app_server_socket','capture_app_server_workdir'})
_MANAGED_ROLE_POLICY = {
    'provider':'codex','model':'gpt-6.2-sol','capture_app_server_roles':True,
    'reasoning_effort':'low','timeout':None,'codex_job_timeout':None,
}
_MANAGED_OBSOLETE = frozenset({
    'provider','capture_app_server_roles','capture_app_server_session',
    'auto_process_fresh_mac','processing_session_ids','source_event_ids','queue_sessions_revision',
})


def managed_service_connections(service):
    """Admit old stock JSON on upgrade; only binding fields survive normalization."""
    if type(service) is not dict or not _MANAGED_CONNECTIONS <= service.keys():
        raise ValueError('Managed Base requires its stock App Server connection')
    defaults = {field.name:field.default for field in fields(ServiceConfig)
                if field.default is not MISSING}
    defaults.update(_MANAGED_ROLE_POLICY)
    for name,value in service.items():
        if name in _MANAGED_CONNECTIONS or name in _MANAGED_OBSOLETE:
            continue
        if name in ('db','_deployment_stage') or name not in defaults:
            raise ValueError('Invalid managed Base service setting')
        if name=='source_workers':
            if type(value) is int and value>0:
                continue # Legacy launcher number was already superseded by owner policy.
        else:
            expected=defaults[name]
            if type(expected) is tuple and type(value) is list:
                value=tuple(value)
            if type(value) is type(expected) and value==expected:
                continue
        # Do not silently change an explicitly different model/deadline/effort
        # nor any other effective tuning policy when admitting an old file.
        raise ValueError(f'Managed Base service setting differs from stock policy: {name}')
    if any(type(service[name]) is not str or not service[name] for name in _MANAGED_CONNECTIONS):
        raise ValueError('Managed Base requires its stock App Server connection')
    return {name:service[name] for name in sorted(_MANAGED_CONNECTIONS)}


@dataclass(frozen=True)
class Settings:
    stage: str
    state: Path
    origin: str
    browser_port: int
    private_port: int
    service: ServiceConfig
    identity: tuple[str, str]
    private_binding: tuple[Path, Path] | None
    owner_state: Path
    private_token_file: Path | None
    browser_service_host: str | None = None
    sites_tokens: tuple[str, str] | None = field(default=None, repr=False)

    @classmethod
    def load(cls, environ):
        from prototypes.assertion_memory.browser_api.auth import validate_public_origin

        path = Path(environ['ASSERTION_RUNTIME_CONFIG'])
        with os.fdopen(os.open(path, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC), 'rb') as stream:
            config_stat = os.fstat(stream.fileno())
            if not stat.S_ISREG(config_stat.st_mode) or config_stat.st_mode&0o022:
                raise ValueError('untrusted Base runtime configuration')
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError('oversized Base runtime config')
        value = json.loads(raw, object_pairs_hook=_distinct)
        required = {'stage', 'state_directory', 'public_origin', 'browser_port', 'private_port', 'service'}
        optional = {'private_operations', 'private_token_file', 'browser_service_host', 'hosted_sites'}
        if type(value) is not dict or not required <= set(value) <= required | optional:
            raise ValueError('invalid Base runtime config')
        if value['stage'] not in ('test', 'prod'):
            raise ValueError('invalid Base instance protocol label')
        state = Path(value['state_directory'])
        if not state.is_absolute() or state.resolve() != state or state == Path('/'):
            raise ValueError('expected canonical absolute Base state directory')
        origin = validate_public_origin(value['public_origin'])
        if not origin or not urlsplit(origin).netloc:
            raise ValueError('expected explicit Base browser HTTPS origin')
        ports = value['browser_port'], value['private_port']
        if ports[0] == ports[1] or not all(type(p) is int and 1024 <= p <= 65535 for p in ports):
            raise ValueError('expected two distinct Base runtime ports')
        browser_host = None
        if 'browser_service_host' in value:
            from .browser_listener import validate_browser_service_host
            if config_stat.st_uid not in (0, os.geteuid()) or config_stat.st_nlink != 1:
                raise ValueError('expected a protected Base browser binding configuration')
            browser_host = validate_browser_service_host(value['browser_service_host'])
        service = value['service']
        if type(service) is not dict or {'db','_deployment_stage'} & set(service):
            raise ValueError('Base state determines the only database')
        if browser_host is not None:
            service={**managed_service_connections(service),**_MANAGED_ROLE_POLICY}
        else:
            # The managed Base owner policy is the sole live capacity setting.
            # Old VM files may contain a launcher-only count; continue validating
            # it, but do not let it diverge from the live API default. Standalone
            # CLI ServiceConfig keeps its explicit worker count.
            legacy_workers = service.get('source_workers', DEFAULTS['utterances'])
            if type(legacy_workers) is not int or legacy_workers < 1:
                raise ValueError('source_workers outside admitted range')
            service = {**service, 'source_workers': DEFAULTS['utterances']}
        release = environ['ASSERTION_RUNTIME_RELEASE']
        digest = environ['ASSERTION_RUNTIME_GENERATION']
        if not re.fullmatch(r'assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+', release) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('expected admitted Base release identity')
        database, owner_state = state/'memory.sqlite3', state/'graph-state'
        private_binding = None
        if 'private_operations' in value:
            if browser_host is not None:
                raise ValueError('legacy private authority is not a managed OCI runtime setting')
            binding = value['private_operations']
            if (config_stat.st_uid != 0 or type(binding) is not dict
                    or set(binding) != {'release_root','authority_directory','database_path','owner_state_directory'}):
                raise ValueError('expected explicit root-owned private Base binding')
            release_root, authority, database, owner_state = (
                Path(binding[k]) for k in ('release_root','authority_directory','database_path','owner_state_directory'))
            for destination in (release_root, authority, database, owner_state):
                if not destination.is_absolute() or destination.resolve(strict=True) != destination:
                    raise ValueError('wrong private Base destination')
            private_binding = release_root, authority
        token_file = None
        if 'private_token_file' in value:
            expected = state / 'mcp-token'
            if ('ASSERTION_RUNTIME_PRIVATE_TOKEN' in environ
                    or type(value['private_token_file']) is not str
                    or value['private_token_file'] != str(expected)
                    or config_stat.st_uid not in (0, os.geteuid())
                    or config_stat.st_nlink != 1):
                raise ValueError('expected one protected Base token source')
            token_file = expected
        sites_tokens = None
        if 'hosted_sites' in value:
            sites = value['hosted_sites']
            if (private_binding is not None or type(sites) is not dict
                    or set(sites) != {'read_token', 'effects_token'}
                    or config_stat.st_uid not in (0, os.geteuid()) or config_stat.st_nlink != 1
                    or config_stat.st_mode & 0o077 or browser_host is None
                    or any(type(v) is not str or not re.fullmatch(r'[a-f0-9]{64}',v) for v in sites.values())
                    or sites['read_token']==sites['effects_token']):
                raise ValueError('Invalid protected hosted Sites settings')
            sites_tokens=(sites['read_token'],sites['effects_token'])
        return cls(value['stage'], state, origin, *ports,
                   ServiceConfig(db=str(database), _deployment_stage=value['stage'], **service), (release, digest), private_binding,
                   owner_state, token_file, browser_host, sites_tokens)


@contextmanager
def exclusive_instance(state):
    state.mkdir(mode=0o700, exist_ok=True)
    info = state.lstat()
    if (state.resolve(strict=True) != state or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('expected private instance state directory')
    path = state / '.base-runtime.lock'
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise ValueError('untrusted Base instance lock')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def main():
    import uvicorn
    from prototypes.assertion_memory.browser_api.app import create_app
    from prototypes.assertion_memory.browser_api.existing_owner_store import ExistingOwnerStore
    from .browser_listener import browser_listener
    from .browser_owner_binding import NativeOwnerAuthority, base_owner_browser
    from .browser_surface import browser_surface
    from .queue_rest import exact_database
    from .processing_control import Conflict

    settings = Settings.load(os.environ)
    token = None
    if settings.private_token_file is None:
        token = load_token(env_var='ASSERTION_RUNTIME_PRIVATE_TOKEN')
        os.environ.pop('ASSERTION_RUNTIME_PRIVATE_TOKEN')
    # Do not pass the owner bootstrap secret to Base's model subprocess.
    password = os.environ.pop('ASSERTION_RUNTIME_OWNER_PASSWORD', None)
    if password is not None and not 12 <= len(password) <= 4096:
        raise ValueError('invalid Base owner enrollment credential')
    database = Path(settings.service.db)
    state = settings.owner_state
    with exclusive_instance(settings.state):
        if settings.private_token_file is not None:
            token = load_token(settings.private_token_file)
        if database.exists() or database.is_symlink():
            exact_database(database)
        owner_db = state / 'viewer.sqlite3'
        first_owner = not (owner_db.exists() or owner_db.is_symlink())
        if first_owner and (not password or state.is_symlink()):
            raise ValueError('initial Base owner enrollment credential required')
        if not first_owner:
            ExistingOwnerStore(state)  # Verify metadata before opening the existing owner store.
        factory = None
        if settings.private_binding is not None:
            from .private_http_binding import portable_neutral_factory
            factory = portable_neutral_factory(settings.stage,*settings.private_binding,
                                               database,token,artifact=settings.identity)
        elif settings.browser_service_host is not None:
            # The stock managed OCI layout uses one Base factory. Sites
            # credential presence binds Sites only; machine authorization is
            # independently verified against the lane's existing registry.
            from .private_http_binding import oci_factory
            factory = oci_factory(settings.stage,database,token,settings.identity,settings.sites_tokens)
        identity = factory.release_identity if factory is not None else lambda: settings.identity
        parent = None
        failed = False
        expected_file = None

        def stop_parent():
            nonlocal failed
            failed = True
            parent.should_exit = True

        @contextmanager
        def release_lease():
            # The parent holds the process-lifetime exclusive state lock. This
            # read lease inherits its lifetime; it is not an OS privilege grant.
            identity()
            if exact_database(database) != expected_file:
                raise Conflict('Base database identity changed')
            yield

        def browser_lifespan(*, interactive_active, private_owner_queue):
            nonlocal expected_file
            expected_file = exact_database(database)
            def ready():
                identity()
                return exact_database(database) == expected_file

            browser = base_owner_browser(stage=settings.stage, config=settings.service,
                verified_identity=identity, release_lease=release_lease,
                interactive_enabled=interactive_active,
                authority=NativeOwnerAuthority(database, ready, True, True, True),
                machine_devices=getattr(factory,'machine_device_registry',None))
            graph = create_app(database, state,
                password=password if first_owner else None, public_origin=settings.origin,
                browser_owner_api=browser, owner_snapshot_events=True, discover_legacy_dashboard=False)
            surface = browser_surface(graph)
            if settings.sites_tokens is not None:
                from .sites_browser_lane import attach_hosted_sites
                surface = attach_hosted_sites(surface, app, settings.stage)
            return browser_listener(surface, settings.browser_port,
                                    on_failure=stop_parent, service_host=settings.browser_service_host)

        app = create_http_app(settings.service, token, urlsplit(settings.origin).netloc,
                              port=settings.private_port, browser_lifespan=browser_lifespan, neutral_factory=factory)
        parent = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=settings.private_port,
            lifespan='on', workers=1, access_log=False, log_level='warning', proxy_headers=False))
        parent.run()
        if failed or not parent.started:
            raise RuntimeError('Base runtime listeners failed')


if __name__ == '__main__':
    main()
