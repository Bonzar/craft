"""Live, isolated 10+1 acceptance for unified assertion/question processing."""

import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from traceback import walk_tb

HERE = Path(__file__).resolve().parent
DEFAULT_REPO = HERE.parents[2]
TEXT_DIGEST = '7fb4eca6895302f7fccb407812f350c40df0a7b9cbe2da847baad48060167037'
CONTINUATION_DIGEST = '3a60ce4f1a94cf147f96353c4d9e8d2c19da1bb79568159a1f61fc872e0207cf'
DATE_TOPIC = re.compile(r'когда|дат[аыуе]|срок|к какому|в какой день', re.I)
DATE_VALUE = re.compile(r'\b(?:0?3|третьего|третье)\s+декабр|2026-12-03|\b03[./]12[./]2026\b', re.I)
UNKNOWN = re.compile(
    r'не\s+извест|неизвест|не\s+(?:назван|указан|сообщ[её]н|уточн[её]н|определ[её]н|установл|зафиксир|подтвержд)'
    r'|нет\s+(?:данных|информац|точной\s+дат)|(?:данных|информации|сведений)[^.]{0,60}\sнет'
    r'|точн\w*\s+дат\w*[^.]{0,45}\sнет', re.I,
)


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def question_failure_receipt(error, source_event_id, trace_id):
    """Report only static code locations; never the exception message or any source text."""
    frames = []
    for frame, line in walk_tb(error.__traceback__):
        module = frame.f_globals.get('__name__', '')
        if module.startswith('prototypes.assertion_memory.'):
            frames.append({'module': module, 'function': frame.f_code.co_name, 'line': line})
    return {'trace_id': trace_id, 'source_event_id': source_event_id,
            'exception_type': type(error).__name__, 'frames': frames[-8:]}


def require(predicate, message):
    if not predicate:
        raise RuntimeError(message)


def emit(stage, **payload):
    print(json.dumps({'stage': stage, **payload}, ensure_ascii=False, sort_keys=True), flush=True)


def load_fixture():
    manifest = json.loads((HERE / 'manifest.json').read_text(encoding='utf-8'))
    original = (HERE / 'kompus.txt').read_bytes()
    last = (HERE / 'input-11.txt').read_bytes()
    require(sha(original) == TEXT_DIGEST == manifest['fixture_sha256'], 'ten-input corpus digest differs')
    require(sha(last) == CONTINUATION_DIGEST == manifest['input_11']['sha256'], 'input #11 digest differs')
    turns = original.decode('utf-8').splitlines()
    require(len(turns) == len(set(turns)) == 10, 'expected ten distinct, ordered fixture messages')
    require(manifest['selected'] == 'paper_arrival' and manifest['input_11']['position'] == 10
            and len(last) == manifest['input_11']['utf8_bytes']
            and last.decode('utf-8') == manifest['input_11']['text'], 'continuation metadata differs')
    turns.append(last.decode('utf-8'))
    require([sha(turn.encode('utf-8')) for turn in turns] == manifest['ordered_input_sha256'],
            'ordered per-input digests differ')
    return manifest, turns


def paper_arrival(thought, *, allow_assertion=False):
    text = thought.text
    question = thought.question or ''
    combined = question + ' ' + text
    return bool(re.search(r'бумаг', combined, re.I) and re.search(r'[aа]4', combined, re.I)
                and (DATE_TOPIC.search(question)
                     or allow_assertion and (DATE_VALUE.search(text) or DATE_TOPIC.search(text))))


def depends_on_event(store, thought, event_id):
    pending = [thought] if thought is not None else []
    seen = set()
    while pending:
        row = pending.pop()
        if (row.id, row.version) in seen:
            continue
        seen.add((row.id, row.version))
        for basis in row.bases:
            if basis.get('event_id') == event_id:
                return True
            if 'thought_id' in basis:
                resolved = store.get(basis['thought_id'], basis['version'])
                if resolved is not None:
                    pending.append(resolved)
    return False


def matching_old_unknown(store, first_event_id):
    candidates = [t for t in store.list_thoughts() if paper_arrival(t) and UNKNOWN.search(t.text)
                  and not DATE_VALUE.search(t.text) and depends_on_event(store, t, first_event_id)]
    require(len(candidates) == 1,
            f'exactly one naturally saved A4 arrival unknown must exist after ten turns, found {len(candidates)}')
    require(candidates[0].version == 1, 'the original unknown must be version 1')
    return candidates[0]


def verify_final_state(store, prior, first_event_id, last_event_id):
    retained = store.get(prior.id, prior.version)
    current = store.get(prior.id)
    require(retained == prior, 'the previous version was lost or changed')
    require(current is not None and current.version == prior.version + 1,
            'the original unknown did not advance on the same ID to exactly version 2')
    require(DATE_VALUE.search(current.text) and not UNKNOWN.search(current.text),
            'the exact updated thought does not confirm the input #11 date')
    require(any(b.get('event_id') == last_event_id and b.get('span') for b in current.bases),
            'version 2 does not cite a pinned fragment of input #11')
    duplicates = [t.id for t in store.list_thoughts() if t.id != current.id
                  and paper_arrival(t, allow_assertion=True)
                  and ((DATE_VALUE.search(t.text) and depends_on_event(store, t, last_event_id))
                       or (UNKNOWN.search(t.text) and depends_on_event(store, t, first_event_id)))]
    require(not duplicates, f'separate current thought duplicates the A4 arrival result: {duplicates}')
    return current


def visible_lineage(path):
    from apps.graph_viewer.server.providers.canonical_thoughts import capture

    graph = capture(path, 'assertion-memory')
    return [edge for edge in graph['edges']
            if edge.get('kind') == 'thought_question_origin'
            and edge.get('source_is_current') and edge.get('target_is_current')
            and edge['source_ref']['thought_id'] != edge['target_ref']['thought_id']]


def verify_connected_graph_document(graph, expected):
    """Require one weak component of real, current thought-to-thought edges."""
    def ref(value):
        return value['thought_id'], value['version']

    visible = {ref(node['thought_ref']) for node in graph['nodes']
               if node.get('is_current') and node.get('thought_ref')}
    expected = set(expected)
    missing = expected - visible
    require(not missing, f'current thoughts are missing from the graph: {sorted(missing)}')
    require(expected, 'no current thoughts to check for graph connectivity')
    adjacency = {key: set() for key in expected}
    pairs = set()
    for edge in graph['edges']:
        if (edge.get('kind') not in ('thought_basis', 'thought_question_origin', 'thought_relation')
                or not edge.get('source_is_current') or not edge.get('target_is_current')
                or not edge.get('source_ref') or not edge.get('target_ref')):
            continue
        a, b = ref(edge['source_ref']), ref(edge['target_ref'])
        if a == b or a not in expected or b not in expected:
            continue
        adjacency[a].add(b)
        adjacency[b].add(a)
        pairs.add(tuple(sorted((a, b))))
    components, unseen = [], set(expected)
    while unseen:
        root = min(unseen)
        unseen.remove(root)
        group, pending = [root], [root]
        while pending:
            for neighbor in sorted(adjacency[pending.pop()] & unseen):
                unseen.remove(neighbor)
                group.append(neighbor)
                pending.append(neighbor)
        components.append(sorted(group))
    components.sort(key=lambda component: (-len(component), component[0]))
    require(len(components) == 1,
            f'current thought graph has {len(components)} connected components; '
            f'sizes={[len(group) for group in components]}; example thought per component='
            f'{[group[0] for group in components]}')
    return {'current_thoughts': len(expected), 'connected_components': 1,
            'linked_thought_pairs': len(pairs)}


def verify_connected_graph(path, thought_store):
    from apps.graph_viewer.server.providers.canonical_thoughts import capture

    return verify_connected_graph_document(
        capture(path, 'assertion-memory'),
        {(thought.id, thought.version) for thought in thought_store.list_thoughts()},
    )


def dispatch_source_worker(config, repo, work, timeout, *, audit_case=None):
    launch = ['-m', 'prototypes.assertion_memory.mcp_server'] if audit_case is None else [
        str(Path(__file__).with_name('native_audit_worker.py').resolve()), audit_case]
    argv = [sys.executable, *launch, '--worker-config-json', json.dumps(asdict(config), ensure_ascii=False)]
    with (work / 'source-worker.log').open('ab') as output:
        child = subprocess.Popen(argv, cwd=repo, stdout=output, stderr=output)
        try:
            rc = child.wait(timeout=max(timeout, .01))
        except subprocess.TimeoutExpired:
            child.send_signal(signal.SIGUSR1)
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            raise RuntimeError('source supervisor exceeded the turn deadline')
    require(rc == 0, f'source supervisor exited with status {rc}')


def queue_state(path, event_id):
    from prototypes.assertion_memory.storage import MemoryStore

    with MemoryStore(path) as store, store.transaction() as db:
        source = db.execute('SELECT status,phase,error FROM memory_capture_jobs WHERE id=?',
                            (event_id,)).fetchone()
        counts = {}
        for lane, table, status in (
                ('query', 'memory_interactive_queries', 'state'),
                ('maintenance', 'memory_thought_work', 'status'),
                ('pair_review', 'memory_thought_pair_reviews', 'status')):
            exists = db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',
                                ('table', table)).fetchone()
            counts[lane] = dict(db.execute(f'SELECT {status},count(*) FROM {table} GROUP BY {status}')
                                ) if exists else {}
    return tuple(source), counts


async def drain(config, repo, work, event_id, timeout):
    deadline = monotonic() + timeout
    while True:
        await asyncio.to_thread(dispatch_source_worker, config, repo, work, deadline - monotonic())
        while True:
            source, lanes = queue_state(config.db, event_id)
            if source[0] != 'completed' or source[1] != 'done':
                raise RuntimeError(f'raw source did not complete: status={source[0]}, '
                                   f'phase={source[1]}, receipt={source[2]}')
            require(not lanes['query'].get('failed'), f'hosted question work failed: {lanes}')
            require(not lanes['maintenance'].get('failed'), f'maintenance work failed: {lanes}')
            require(monotonic() < deadline, f'turn deadline exceeded: {lanes}')
            if sum(lanes['query'].get(key, 0) for key in ('queued', 'running')):
                await asyncio.sleep(0.2)
                continue
            break
        if not sum(lanes['maintenance'].get(key, 0) for key in ('pending', 'running')):
            return lanes
        # A hosted question may have created dependent work after the source
        # supervisor released its lock; dispatch only that still-pending work.
        await asyncio.sleep(0.2)


async def live(args, manifest, turns, work):
    from prototypes.assertion_memory.capture_app_server_entry import configured_capture_cycle
    from prototypes.assertion_memory.mcp_server import ServiceConfig, _query_with_connection
    from prototypes.assertion_memory.query_jobs import QueryJobs
    from prototypes.assertion_memory.storage import MemoryStore

    identity = manifest['input_11']
    session, scope = identity['session_id'], identity['scope']
    db_path = str(work / 'synthetic.sqlite3')
    config = ServiceConfig(db=db_path, provider='codex', model='gpt-6.2-sol',
                           source_workers=1, worker_idle_seconds=.2,
                           processing_session_ids=(session,), capture_app_server_roles=True)
    require('ASSERTION_MEMORY_LOCAL_CAPTURE_QUERY_SESSION' not in os.environ,
            'disable the obsolete fixture-query lane; this run uses the ordinary source worker')
    with MemoryStore(db_path) as store:
        config.service(store)
    factory = configured_capture_cycle(config)

    def run_question(*, source_event_id=None, **arguments):
        from prototypes.assertion_memory.query_timing import current_trace_id

        try:
            return _query_with_connection(config, capture_bound=source_event_id is not None,
                                          capture_query_cycle=factory, source_event_id=source_event_id, **arguments)
        except Exception as error:
            emit('query_failure_detail', **question_failure_receipt(error, source_event_id, current_trace_id()))
            raise

    jobs = QueryJobs(db_path, run_question, lambda **_: None)
    event_ids = []
    async with jobs.lifespan():
        limit = 1 if args.first_turn_only else len(turns)
        for position, text in enumerate(turns[:limit]):
            with MemoryStore(db_path) as store:
                service = config.service(store)
                ack = service.capture_message(
                    session, f'{session}-{position:02}', identity['actor_id'], 'user', text, position,
                    f'urn:assertion-memory-eval:{session}:{position}', scope,
                )
            event_id = ack['event']['id']
            event_ids.append(event_id)
            emit('queued', turn=position + 1, event_id=event_id, digest=sha(text.encode('utf-8')))
            if position == 10:
                require(event_id == identity['event_id'], 'capture receipt for exact input #11 differs from the manifest')
            lanes = await drain(config, args.repo, work, event_id, args.turn_timeout)
            with MemoryStore(db_path) as store:
                thought_store = config.service(store).thoughts
                graph_links = visible_lineage(Path(db_path))
                emit('settled', turn=position + 1, current_thoughts=len(thought_store.list_thoughts()),
                     visible_current_autolinks=len(graph_links), lanes=lanes)
                if position == 9:
                    require(graph_links, 'no current, visible automatic question lineage after the first ten turns')
                    prior = matching_old_unknown(thought_store, event_ids[0])
                    anchored_links = [edge for edge in graph_links if edge['source_ref'] ==
                                      {'thought_id': prior.id, 'version': prior.version}
                                      and depends_on_event(
                                          thought_store, thought_store.get(
                                              edge['target_ref']['thought_id'], edge['target_ref']['version']),
                                          event_ids[0])]
                    require(anchored_links, 'the exact prior unknown must have a visible automatic-question origin')
                    emit('unknown_before_continuation', thought_id=prior.id, version=prior.version)
                if position == 10:
                    current = verify_final_state(thought_store, prior, event_ids[0], event_id)
                    require(graph_links, 'no current, visible automatic question lineage after the continuation')
                    connectivity = verify_connected_graph(Path(db_path), thought_store)
                    emit('pass', mode='live-stock-app-server', thought_id=current.id, version=current.version,
                         retained_previous_version=prior.version, visible_current_autolinks=len(graph_links),
                         inputs=len(event_ids), **connectivity)
        if args.first_turn_only:
            emit('diagnostic_only', mode='live-stock-app-server', inputs=1, full_acceptance=False)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo', type=Path, default=DEFAULT_REPO)
    p.add_argument('--check-fixture', action='store_true', help='Check exact inputs; no provider or database')
    p.add_argument('--first-turn-only', action='store_true', help='Diagnose App Server locally; this cannot pass acceptance')
    p.add_argument('--turn-timeout', type=float, default=600, help='Maximum seconds to settle each input')
    args = p.parse_args()
    require(0 < args.turn_timeout <= 7200, 'turn deadline must be between 0 and 7200 seconds')
    manifest, turns = load_fixture()
    if args.check_fixture:
        emit('fixture_verified', inputs=len(turns), acceptance=False, model_calls=0, sha256=manifest['ordered_input_sha256'])
        return 0
    args.repo = args.repo.resolve(strict=True)
    sys.path.insert(0, str(args.repo))
    with TemporaryDirectory(prefix='craft-unified-eval-') as work:
        try:
            asyncio.run(live(args, manifest, turns, Path(work)))
        except Exception as error:
            emit('fail', mode='live-stock-app-server', error=f'{type(error).__name__}: {error}',
                 full_acceptance=False)
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
