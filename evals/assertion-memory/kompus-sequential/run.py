"""Run ordinary Base capture/worker and query against disposable synthetic databases."""
import argparse, hashlib, json, re, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE_SHA = '7fb4eca6895302f7fccb407812f350c40df0a7b9cbe2da847baad48060167037'
OWNER = 'synthetic-eval-user'

def require(ok, label):
    if not ok:
        raise AssertionError(label)

def inputs():
    blob = (HERE/'kompus.txt').read_bytes()
    require(hashlib.sha256(blob).hexdigest() == SOURCE_SHA, 'fixture digest')
    turns = blob.decode('utf-8').splitlines()
    require(len(turns) == len(set(turns)) == 10, 'ten ordered messages')
    return turns, json.loads((HERE/'progression.json').read_text())

def contains(txt, *patterns):
    return all(re.search(p, txt, re.I|re.S) for p in patterns)

def run(args, turns, progressive):
    sys.path.insert(0, str(args.repo.resolve(strict=True)))
    from prototypes.assertion_memory.mcp_server import ServiceConfig, run_worker
    from prototypes.assertion_memory.storage import MemoryStore
    from apps.graph_viewer.server.providers.canonical_thoughts import capture

    class Eval:
        def __init__(self, db, sessions):
            self.cfg = ServiceConfig(db=str(db), provider='codex', model=args.model,
                                     embedding_mode='lexical', source_workers=1,
                                     worker_idle_seconds=1, processing_session_ids=tuple(sessions))
            with MemoryStore(db) as store:
                self.cfg.service(store)

        def service(self, fn):
            with MemoryStore(self.cfg.db) as store:
                return fn(self.cfg.service(store))

        def counts(self):
            with MemoryStore(self.cfg.db) as store, store.transaction() as db:
                return tuple(db.execute(q).fetchone()[0] for q in (
                    'SELECT count(*) FROM memory_raw_events',
                    "SELECT count(*) FROM memory_capture_jobs WHERE event_id IS NOT NULL AND status='completed'",
                    "SELECT count(*) FROM memory_capture_jobs WHERE event_id IS NOT NULL AND status!='completed'",
                    "SELECT count(*) FROM memory_thought_work WHERE status!='completed'",
                    "SELECT count(*) FROM memory_thought_work WHERE status='completed'",
                ))

        def drain(self):
            for _ in range(5):
                before = self.counts()
                if not (before[2] or before[3]):
                    return before
                run_worker(self.cfg, limit=8)
                after = self.counts()
                if before == after:
                    break
            result = self.counts()
            require(result[2:4] == (0,0), 'ordinary worker reached terminal success')
            return result

        def turn(self, scope, position, text, *, replay=False):
            old=self.counts()
            written=self.service(lambda s:s.capture_message(scope, f'{scope}-{position:02}',
                OWNER,'user',text,position,f'urn:assertion-memory-eval:{scope}:{position}',scope))
            now=self.drain()
            require(now[0] == old[0]+(not replay) and now[1] == old[1]+(not replay),'exact single-source ingestion')
            if replay:
                require(old == now, 'immutable upstream retry does not enqueue new work')
            return written

        def graph(self):
            return capture(Path(self.cfg.db), 'assertion-memory')

        def answer(self, scope, question):
            out=self.service(lambda s:s.query(question,scope=scope))
            self.drain()
            require(out.get('answer_accepted') is True and out.get('answer_payload_complete') is True,
                    'verified useful answer/unknown was not durably published')
            require(isinstance(out.get('view_id'),str) and type(out.get('version_id')) is int,
                    'answer comes from ordinary versioned head')
            return out

    with tempfile.TemporaryDirectory(prefix='kompus-sequential-eval-') as d:
        work=Path(d)
        if args.case in ('kompus','all'):
            fixture=Eval(work/'kompus.sqlite3',['kompus-sequential'])
            for i,message in enumerate(turns):
                fixture.turn('kompus-sequential', i, message)
            fixture.turn('kompus-sequential', 9, turns[-1], replay=True)
            require(fixture.counts()[:4] == (10,10,0,0),'ten terminal independent source turns')
            view=fixture.graph()
            require(bool(view['nodes']),'observable graph from live worker')
            nodes={row['id'] for row in view['nodes']}
            require(all(edge['from_id'] in nodes and edge['to_id'] in nodes for edge in view['edges']),
                    'no dangling projected semantic/derivation edge')
            head=fixture.service(lambda s:s.thoughts.list_thoughts())
            read=[row.text for row in head]
            for key,terms in {
                'corporate_customer_reserve':(r'корпоративн',r'резерв'),
                'shelf_policy_near_checkout':(r'касс',r'гелев'),
                'school_kit_composition':(r'тетрад',r'карандаш',r'линей',r'ластик'),
                'stapler_fault':(r'степлер',r'заеда|неисправ'),
                'supplier_list':(r'\bлист[ауом]*\b',r'постав|заказ|картон'),
            }.items():
                require(any(contains(txt,*terms) for txt in read), 'grounded claim '+key)
            for txt in read:
                for sent in re.split(r'[.!?;]+',txt):
                    require(not contains(sent,r'склад',r'хран|остат',r'гелев|шариков|блокнот'),
                            'unsupported assertion about what the warehouse stores')
            print(json.dumps(dict(case='kompus',raw=10,thoughts=len(head),projected_edges=len(view['edges']),
                                  completed_maintenance=fixture.counts()[4]),ensure_ascii=False))
        if args.case in ('progression','all'):
            shop,other='kompus-shop','kompus-beta'
            fixture=Eval(work/'progression.sqlite3',[shop,other])
            seq=progressive['store_scope']
            fixture.turn(other,0,progressive['other_scope'])
            fixture.turn(shop,0,seq[0])
            q=progressive['question']
            unknown=fixture.answer(shop,q)
            require(contains(unknown['answer'],r'не указ|неизвест|не установлен|не подтверж|не определ|нет сведений'),
                    'unknown answer states coverage limit')
            repeated=fixture.answer(shop,progressive['paraphrase'])
            pinned=lambda a:(a['view_id'],a['version_id'])
            require(pinned(repeated)==pinned(unknown),'same semantic question must reuse exact head')
            fixture.turn(shop,1,seq[1])
            partial=fixture.answer(shop,q)
            require(contains(partial['answer'],r'\bлист\b',r'не указ|неизвест|не установлен|не подтверж|не определ|нет сведений'),
                    'partial answer has verified supplier and explicitly unknown warranty')
            fixture.turn(shop,2,seq[2])
            full=fixture.answer(shop,q)
            require(contains(full['answer'],r'\bлист\b',r'24|двадцать четыре'), 'full supported answer')
            require(unknown['view_id']==partial['view_id']==full['view_id'] and
                    unknown['version_id']<partial['version_id']<full['version_id'], 'same head with three ordered versions')
            for till in (unknown,partial,full):
                require(not contains(till['answer'],r'\bлуч\b|гарантия.{0,10}6 месяц'),
                        'homonym scope cannot supply answer evidence')
            history=fixture.service(lambda s:s.thoughts.versions(full['view_id']))
            require({unknown['version_id'],partial['version_id'],full['version_id']} <= {t.version for t in history},
                    'old verified versions stay available')
            print(json.dumps(dict(case='progression',identity_reused=True,retained_states=3)))
    return 0

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--repo',type=Path)
    ap.add_argument('--model',help='explicit already-authorized normal Codex model')
    ap.add_argument('--case',choices=('kompus','progression','all'),default='all')
    ap.add_argument('--check-fixture',action='store_true')
    args=ap.parse_args()
    turns,extra=inputs()
    if args.check_fixture:
        print(f'OK: {len(turns)} exact sequential inputs sha256={SOURCE_SHA}')
        return 0
    if not args.repo or not args.model:
        ap.error('--repo and --model are required for actual worker run')
    return run(args,turns,extra)

if __name__ == '__main__':
    try:
        sys.exit(main())
    except AssertionError as error:
        print(f'RED: {error}',file=sys.stderr)
        sys.exit(1)
