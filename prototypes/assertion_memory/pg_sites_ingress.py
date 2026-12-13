"""Sites ingress for the bounded, attested PostgreSQL TEST operation catalog."""
from hashlib import sha256

from .mcp_server import _register_read_tools
from .operation_registry import OperationRegistry
from .pg_stock_intake_review import ScopedPGQueryJobs, _PRINCIPAL


class _SitesOperations:
    def __init__(self, reader, query):
        self.reader = reader
        self.registry = OperationRegistry()
        self.query = query
        _register_read_tools(self.registry, self, None, query_jobs=self.query_jobs)

    async def query_jobs(self, **arguments):
        # The existing client may omit scope and session. A signed single
        # scope is an unambiguous default; the database still checks its grant.
        if (arguments['query_job_id'] is None and arguments['request_session_id'] is None
                and arguments['scope'] is None and len(self.reader.scopes) == 1):
            ((arguments['request_session_id'], arguments['scope']),) = self.reader.scopes
        return await self.query(**arguments)

    def descriptors(self):
        declared = self.registry.descriptors()
        return {
            'memory_status': dict(declared['memory_status'],
                description='Read the native source queue overview within the authorized PostgreSQL scope.'),
            'memory_query': dict(declared['memory_query'],
                description='Submit a current scoped question or poll its durable job by ID. '
                            'Omit session and scope only when the signed lane binds a single scope.'),
        }

    async def invoke(self, name, args):
        if name not in ('memory_status', 'memory_query'):
            raise PermissionError('operation outside scoped PostgreSQL Sites')
        return await self.registry.invoke(name, args)

    def status(self, event_id, *, scope, offset, limit, section, catalog_id):
        if event_id is not None or catalog_id is not None or section != 'overview':
            raise ValueError('only scoped PostgreSQL queue overview is available')
        if scope is not None and scope not in {scope for _, scope in self.reader.scopes}:
            raise PermissionError('scope outside attested PostgreSQL lane')
        snapshot = self.reader.snapshot(limit=min(limit, 50), offset=offset, scope_filter=scope)
        queue, = snapshot['queues']
        return {'backend':'postgresql', 'scope':scope, 'source_count':queue['source_count'],
                'processing_control':snapshot['processing_control']}


def make_pg_sites(relay, reader, query_issuer, tokens, machine_fingerprint):
    read, effects = tokens
    fingerprints = [sha256(token.encode('ascii')).hexdigest() for token in tokens]
    if machine_fingerprint in fingerprints:
        raise ValueError('Sites credentials cannot authorize the producer route')
    # The scoped SQL issuer must independently recognize this dedicated Sites
    # principal. Never borrow the machine producer's grant or caller scope.
    selector = sha256(('base-machine-grant-v1:test:' + fingerprints[1]).encode()).hexdigest()
    query = ScopedPGQueryJobs(query_issuer, reader.schema, frozenset(reader.scopes), reader.scopes[0])
    operations = _SitesOperations(reader, query)
    catalog = {'tools': {
        name: dict(canonicalInputSchema=descriptor['inputSchema'], description=descriptor['description'],
                   readOnlyHint=name == 'memory_status',
                   capability_projections={'intake_process':descriptor['inputSchema']} if name == 'memory_query' else {})
        for name, descriptor in operations.descriptors().items()
    }}
    read_catalog = {'tools':{name:dict(entry, capability_projections={}) for name,entry in catalog['tools'].items()}}
    handler = relay.make_app(
        {'lane':'test', 'base_release':reader.identity[0], 'enabled_capabilities':['baseline_read','intake_process'],
         'require_catalog_identity':True, 'sites_full_catalog':True, 'durable_query_jobs':True,
         'scoped_pg_sites':True, 'read_catalog_sha256':relay.digest(read_catalog)},
        {'catalog':catalog, 'catalog_sha256':relay.digest(catalog)},
        read, lambda:reader.identity, effect_token=effects, operations=operations)

    async def invoke(scope, receive, send):
        context = _PRINCIPAL.set(selector if scope.get('path') == '/memory-mcp-test-effects' else None)
        try:
            await handler(scope, receive, send)
        finally:
            _PRINCIPAL.reset(context)

    invoke.neutral = (frozenset(('/memory-mcp-test-tools','/memory-mcp-test-effects')), invoke)
    return invoke
