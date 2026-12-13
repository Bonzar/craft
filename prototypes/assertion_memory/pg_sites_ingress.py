"""Sites ingress for the bounded, attested PostgreSQL TEST operation catalog."""
from hashlib import sha256
import json
from types import SimpleNamespace

from .capture import RawEvent
from .thought_source_policy import event_eligibility
from .mcp_server import _register_read_tools, _register_write_tools
from .service import MemoryService, _event_descriptor, _text_page
from .operation_registry import OperationRegistry
from .pg_stock_intake_review import ScopedPGQueryJobs, _PRINCIPAL, _pack, _sql


READ = frozenset(('memory_status', 'memory_source'))
EFFECTS = frozenset(('memory_query', 'memory_capture_message', 'memory_process'))


class _SitesOperations:
    def __init__(self, reader, query, issuer, wake):
        self.reader = reader
        self.registry = OperationRegistry()
        self.query = query
        self.issuer = issuer
        _register_read_tools(self.registry, self, None, query_jobs=self.query_jobs)
        self.wake = wake
        _register_write_tools(self.registry, self,SimpleNamespace(start=self.start),False)

    def start(self, limit):
        if limit != 100:
            raise ValueError('the resident Sites worker uses managed scheduling')
        self.wake()
        return {'scheduled':True,'resident_worker':True}

    def capture_message(self, session_id, message_id, actor_id, role, text, position, source, scope,
                        *, source_message_at, source_message_clock_basis, timezone, delivery,
                        artifact_ids, **extra):
        principal = _PRINCIPAL.get()
        pair = (session_id,scope)
        if not principal or pair not in self.query.scopes:
            raise PermissionError('exact attested Sites capture scope required')
        if delivery is not None or artifact_ids or extra or role not in ('user','assistant'):
            raise ValueError('unsupported Sites single capture arguments')
        row = dict(session_id=session_id,message_id=message_id,actor_id=actor_id,role=role,text=text,
                   source=source,scope=scope,position=position,source_message_at=source_message_at,
                   source_message_clock_basis=source_message_clock_basis,timezone=timezone)
        def digest(value):
            return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',', ':')).encode()).hexdigest()
        batch = digest(['base-sites-single-v1',session_id,message_id])
        selected = self.query.selector(principal,pair)
        packed = _pack(row,batch,allow_unknown_clock=True)
        found = _sql(self.issuer,f'SELECT {self.reader.schema}.admit_sites_single(%s,%s,%s,%s,%s::jsonb)',
                     (selected,batch,digest([message_id]),digest(packed),json.dumps(packed,ensure_ascii=False)))
        if found is None or found[0] is None:
            raise PermissionError('Sites capture authority refused')
        evidence, = found[0]['events']
        event = RawEvent(**dict(evidence,metadata=json.loads(evidence['metadata'])))
        self.wake()
        return {'event':_event_descriptor(event),'job':found[0]['job'],'replayed':found[0]['replayed']}

    def source(self, record_id, start, end, *, section, offset, limit, snapshot_id, correction_revision=None):
        principal = _PRINCIPAL.get()
        if not principal:
            raise PermissionError('exact Sites read authority required')
        if snapshot_id is not None or correction_revision is not None or (start is None)!=(end is None):
            raise ValueError('only immutable raw source is available')
        found = _sql(self.query.issuer,f'SELECT {self.reader.schema}.read_sites_source(%s::text[],%s)',
                     (self.query.selectors(principal),record_id))
        if found is None or found[0] is None:
            raise PermissionError('source outside attested Sites scope')
        evidence = found[0]
        if not event_eligibility(evidence)['allowed']:
            raise PermissionError('source outside attested Sites scope')
        event = RawEvent(**dict(evidence,metadata=json.loads(evidence['metadata'])))
        if start is not None:
            return MemoryService._source_span(None,record_id,event,None,start,end)
        if section not in ('text','overview','metadata'):
            raise ValueError('only immutable raw source is available')
        value = {'text':event.prompt,'overview':_event_descriptor(event),'metadata':event.metadata}[section]
        return _text_page(value,'memory_source',dict(record_id=record_id,section=section),offset,limit,plain=section=='text')


    async def query_jobs(self, **arguments):
        # The existing client may omit scope and session. A signed single
        # scope is an unambiguous default; the database still checks its grant.
        if (arguments['query_job_id'] is None and arguments['request_session_id'] is None
                and arguments['scope'] is None and len(self.reader.scopes) == 1):
            ((arguments['request_session_id'], arguments['scope']),) = self.reader.scopes
        return await self.query(**arguments)

    def descriptors(self):
        declared = self.registry.descriptors()
        selected = {name:declared[name] for name in READ | EFFECTS}
        selected['memory_status']['description'] = 'Read the bounded native PostgreSQL source queue overview.'
        selected['memory_source']['description'] = 'Read an exact immutable raw event or a byte-preserving source span.'
        selected['memory_query']['description'] = 'Submit a current scoped question or poll its durable job by ID.'
        return selected

    async def invoke(self, name, args):
        if name not in READ | EFFECTS:
            raise PermissionError('operation outside scoped PostgreSQL Sites')
        if name == 'memory_process' and any(args.get(field) is not None for field in
                                          ('retry_job_id','session_ids','source_event_ids')):
            raise PermissionError('selected retries are not exposed in the PG Sites lane')
        return await self.registry.invoke(name, args)

    def status(self, event_id=None, *, scope=None, offset=0, limit=100, section='overview', catalog_id=None):
        if event_id is not None or catalog_id is not None or section != 'overview':
            raise ValueError('only scoped PostgreSQL queue overview is available')
        if scope is not None and scope not in {scope for _, scope in self.reader.scopes}:
            raise PermissionError('scope outside attested PostgreSQL lane')
        snapshot = self.reader.snapshot(limit=min(limit, 50), offset=offset, scope_filter=scope)
        queue, = snapshot['queues']
        return {'backend':'postgresql', 'scope':scope, 'source_count':queue['source_count'],
                'processing_control':snapshot['processing_control']}


def make_pg_sites(relay, reader, query_issuer, tokens, machine_fingerprint, *, capture_issuer, wake):
    read, effects = tokens
    fingerprints = [sha256(token.encode('ascii')).hexdigest() for token in tokens]
    if machine_fingerprint in fingerprints:
        raise ValueError('Sites credentials cannot authorize the producer route')
    # The scoped SQL issuer must independently recognize this dedicated Sites
    # principal. Never borrow the machine producer's grant or caller scope.
    selector = sha256(('base-machine-grant-v1:test:' + fingerprints[1]).encode()).hexdigest()
    query = ScopedPGQueryJobs(query_issuer, reader.schema, frozenset(reader.scopes), reader.scopes[0])
    operations = _SitesOperations(reader, query, capture_issuer, wake)
    catalog = {'tools': {
        name: dict(canonicalInputSchema=descriptor['inputSchema'], description=descriptor['description'],
                   readOnlyHint=name in READ,
                   capability_projections={'intake_process':descriptor['inputSchema']} if name in EFFECTS else {})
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
        context = _PRINCIPAL.set(selector)
        try:
            await handler(scope, receive, send)
        finally:
            _PRINCIPAL.reset(context)

    invoke.neutral = (frozenset(('/memory-mcp-test-tools','/memory-mcp-test-effects')), invoke)
    return invoke
