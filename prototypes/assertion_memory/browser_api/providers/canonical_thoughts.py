"""Read-only canonical store adapter; compatibility SQLite is viewer-owned only."""
import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from .json_snapshot import JsonSnapshotSource
from .source_ir import materialize

SCHEMA = 'canonical-thought-graph/v1'


def readonly(path, **kwargs):
    connection = sqlite3.connect('file:' + quote(str(path), safe='/') + '?mode=ro', uri=True, timeout=5, **kwargs)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA query_only=ON')
    return connection


def is_canonical(connection):
    row = connection.execute("SELECT 1 FROM sqlite_master WHERE name='viewer_source_info'").fetchone()
    return bool(row and connection.execute('SELECT 1 FROM viewer_source_info WHERE adapter_format=?', (SCHEMA,)).fetchone())


def canonical_enabled(path):
    connection = readonly(Path(path).resolve(strict=True))
    try:
        exists = connection.execute("SELECT 1 FROM sqlite_master WHERE name='memory_thought_runtime'").fetchone()
        return bool(exists and connection.execute('SELECT 1 FROM memory_thought_runtime WHERE singleton=1').fetchone())
    finally:
        connection.close()


def source_for_path(path, state_dir, provider_id='assertion-memory'):
    if canonical_enabled(path):
        return CanonicalThoughtSource(path, state_dir, provider_id)
    from .assertion_memory import AssertionMemorySource
    return AssertionMemorySource(path, provider_id)


def capture(path, provider_id):
    from prototypes.assertion_memory.thought_graph import export_graph
    from prototypes.assertion_memory.thought_store import ThoughtStore
    connection = readonly(path)
    try:
        connection.execute('BEGIN')
        @contextmanager
        def transaction():
            yield connection
        # Bypass schema-writing constructors. These read methods share one pinned
        # query-only transaction, including all exact bases and raw provenance.
        thoughts = ThoughtStore.__new__(ThoughtStore)
        thoughts.store = SimpleNamespace(transaction=transaction)
        thoughts._source_policy_memo = {}
        return export_graph(thoughts, include_history=False, provider_id=provider_id)
    finally:
        connection.close()


def compatibility_document(document):
    if document.get('schema') != SCHEMA or document.get('semantic_model') != 'thought':
        raise ValueError('expected canonical thought graph')
    nodes = []
    for node in document['nodes']:
        if node.get('entity_type') != 'thought' or not isinstance(node.get('thought'), dict):
            raise ValueError('canonical graph contains a non-thought semantic node')
        nodes.append(dict(node, kind=None))
    # The shared viewer IR still accepts saved views for legacy providers.
    # Never synthesize one from a canonical thought: its exact version, text,
    # aliases and evidence are already available through the thought node.
    return dict(document, nodes=nodes, overviews=[], topic_links=[])


class CanonicalThoughtSource(JsonSnapshotSource):
    def __init__(self, path, state_dir, provider_id='assertion-memory'):
        self.source_path = Path(path).resolve(strict=True)
        self.state_dir = state_dir
        self.provider_id = provider_id
        self._lock = threading.Lock()
        self._revision = None
        self._dirty = None
        self._semantic_stamp = None
        self._watch = readonly(self.source_path, check_same_thread=False)
        stat = self.source_path.stat()
        self._identity = (stat.st_dev, stat.st_ino)
        self.revision()

    def database_generation(self):
        from ..database_generation import database_generation
        return database_generation(self.source_path)

    def revision(self):
        with self._lock:
            stat = self.source_path.stat()
            identity = (stat.st_dev, stat.st_ino)
            if identity != self._identity:
                self._watch.close()
                self._watch = readonly(self.source_path, check_same_thread=False)
                self._identity, self._dirty = identity, None
                self._semantic_stamp = None
            dirty = self._watch.execute('PRAGMA data_version').fetchone()[0]
            if dirty == self._dirty:
                return self._revision
            from ..database_generation import LEGACY, epoch_name
            generation=self.database_generation()
            reset_generation=generation[2]
            stamp = (generation, *self._watch.execute('SELECT '
                '(SELECT coalesce(max(rowid),0) FROM memory_thought_versions),'
                '(SELECT count(*) FROM memory_thoughts),'
                '(SELECT coalesce(sum(current_version),0) FROM memory_thoughts),'
                '(SELECT coalesce(max(rowid),0) FROM memory_thought_links),'
                '(SELECT count(*) FROM memory_thought_links),'
                '(SELECT coalesce(sum(length(question)),0) FROM memory_thought_fts)').fetchone())
            # Answer delivery can certify a question already indexed for
            # applicability, without changing the FTS bytes or thought version.
            if any(row[1]=='proofs' for row in self._watch.execute(
                    'PRAGMA table_info(memory_thought_reuse_checks)')):
                stamp += tuple(self._watch.execute(
                    "SELECT count(*),coalesce(max(json_extract(p.value,'$.answered_at')),'') "
                    'FROM memory_thought_reuse_checks AS r,json_each(r.proofs) AS p '
                    "WHERE json_extract(p.value,'$.kind')='answer_receipt'").fetchone())
            else:
                stamp += (0, '')
            if stamp == self._semantic_stamp:
                self._dirty = dirty
                return self._revision
            document = compatibility_document(capture(self.source_path, self.provider_id))
            fingerprint = hashlib.sha256(json.dumps({'adaptation':'canonical-thoughts-only-v3',
                'document':document}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            revision = 'sha256:' + fingerprint
            if revision != self._revision or generation!=getattr(self,'_reset_generation',None):
                # Canonical schema is part of the fingerprint; publishing the
                # complete private IR never touches the source database.
                path = materialize(document,fingerprint,self.state_dir,epoch=epoch_name(generation) if reset_generation!=LEGACY else None)
                self.path, self._revision = path, revision
            self._dirty = dirty
            self._semantic_stamp = stamp
            self._reset_generation = generation
            return self._revision

    def connect(self, **kwargs):
        self.revision()
        with self._lock:
            return super().connect(**kwargs)

    def assertion_membership(self, connection, recorded_cutoff):
        from .base import SOURCE_MEMBERSHIP_POLICY
        revision = connection.execute('SELECT source_revision FROM viewer_source_info').fetchone()[0]
        return frozenset(), [SOURCE_MEMBERSHIP_POLICY, SCHEMA, revision]

    def close(self):
        with self._lock:
            self._watch.close()

    def capabilities(self):
        result = super().capabilities()
        result['capabilities'].update(topics=False, topic_hierarchy=False, live=True)
        result['readiness'] = [{'code': 'canonical_thoughts', 'message': 'Canonical thoughts and exact version bases; unknown timestamps remain unknown'}]
        result['limits']['source_format'] = SCHEMA
        return result
