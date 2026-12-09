"""Run ordinary Base capture/worker and query against disposable synthetic databases."""
import argparse, hashlib, inspect, json, re, sys, tempfile, time
from contextlib import nullcontext
from resume_checkpoint import admit, checkpoint
from worker_drain import emit, settle
from repair_diagnostics import summary as repair_summary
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
    from prototypes.assertion_memory.queue import CaptureQueue
    from prototypes.assertion_memory.thought_processing_selection import maintenance_predicate
    from apps.graph_viewer.server.providers.canonical_thoughts import capture

    class Eval:
        def __init__(self, db, sessions):
            self.cfg = ServiceConfig(db=str(db), provider='codex', model=args.model,
                                     embedding_mode='lexical', source_workers=1,
                                     worker_idle_seconds=1, processing_session_ids=tuple(sessions))
            with MemoryStore(db) as store:
                self.attempts_limit=self.cfg.service(store).queue._max_attempts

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

        def work_rows(self):
            with MemoryStore(self.cfg.db) as store, store.transaction() as db:
                raw=db.execute("SELECT 'raw' AS lane,j.id AS identity,p.position,j.phase,j.status,j.attempts,"
                    "j.available_at,j.lease_until,j.error FROM memory_capture_jobs j "
                    "LEFT JOIN memory_event_positions p ON j.event_id=p.event_id "
                    "WHERE j.event_id IS NOT NULL ORDER BY p.position,j.id").fetchall()
                work=db.execute("SELECT 'maintenance' AS lane,thought_id AS identity,NULL AS position,"
                    "action AS phase,status,attempts,available_at,lease_until,error "
                    "FROM memory_thought_work ORDER BY thought_id").fetchall()
                return [dict(r) for r in (*raw,*work)]

        def drain(self, turn=None):
            observe=lambda stage,rows,now:emit(stage,rows,now,turn)
            try:
                settle(self.work_rows,lambda:run_worker(self.cfg,limit=8),observe,
                       attempts_limit=self.attempts_limit)
            except AssertionError:
                with MemoryStore(self.cfg.db) as store, store.transaction() as db:
                    print(json.dumps({'stage':'durable_repair_receipt','turn':turn,**repair_summary(db)}),flush=True)
                raise
            observe('terminal',self.work_rows(),time.time())
            return self.counts()

        def turn(self, scope, position, text, *, replay=False):
            old=self.counts()
            written=self.service(lambda s:s.capture_message(scope, f'{scope}-{position:02}',
                OWNER,'user',text,position,f'urn:assertion-memory-eval:{scope}:{position}',scope))
            now=self.drain(position)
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

    def eligible(db,thought):
        predicate,params=maintenance_predicate(db,('kompus-sequential',),'w')
        return db.execute('SELECT 1 FROM memory_thought_work w WHERE w.thought_id=? AND '+predicate,
                          (thought,*params)).fetchone() is not None

    resume=args.resume_db
    if resume and args.case not in ('kompus','kompus-continuation'):
        raise AssertionError('resume admits only the original Kompus case')
    stage=nullcontext(str(resume.parent)) if resume else tempfile.TemporaryDirectory(prefix='kompus-sequential-eval-')
    with stage as d:
        work=Path(d)
        if args.case in ('kompus','kompus-continuation','all'):
            captured=(admit(resume,turns,args.resume_checkpoint,
                            inspect.signature(CaptureQueue).parameters['max_attempts'].default,eligible=eligible)
                      if resume else [])
            fixture=Eval(resume if resume else work/'kompus.sqlite3',['kompus-sequential'])
            if resume:
                print(json.dumps(dict(stage='resumed_exact_prefix',inputs=len(captured))),flush=True)
                fixture.drain(len(captured)-1)
            for i,message in enumerate(turns[len(captured):],len(captured)):
                captured.append(fixture.turn('kompus-sequential', i, message)['event']['id'])
            if not resume:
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
            if args.case in ('kompus-continuation','all'):
                choices=json.loads((HERE/'continuations.json').read_text())
                unknown=r'не указ|неизвест|не установлен|не подтверж|не определ|нет сведений|пока неяс|не зафиксирован'
                def inspect_thought_lineage(service):
                    def roots(row, ancestors=()):
                        require(row is not None,'canonical exact ancestor exists')
                        pin=(row.id,row.version)
                        require(pin not in ancestors and len(ancestors)<32,'acyclic exact answer bases')
                        found=set()
                        for b in row.bases:
                            if 'event_id' in b:found.add(b['event_id'])
                            elif 'thought_id' in b:
                                found.update(roots(service.thoughts.get(b['thought_id'],b['version']),(*ancestors,pin)))
                        return found
                    return [(r,tuple(service.engine.question_texts(r)),roots(r))
                            for r in service.thoughts.list_thoughts()]
                def matching(rows,choice,*,looking_for_unknown):
                    expected=captured[choice['old_basis_position']]
                    return [(r,qs,roots) for r,qs,roots in rows if expected in roots
                        and any(contains(q,*choice['question_terms']) for q in qs)
                        and (not looking_for_unknown or contains(r.text,unknown)
                             and not contains(r.text,choice['answer_value']))]
                prior=fixture.service(inspect_thought_lineage)
                pair=next(((choice,result[0][0]) for choice in choices
                           if len(result:=matching(prior,choice,looking_for_unknown=False))==1
                           and matching(prior,choice,looking_for_unknown=True)),None)
                require(pair is not None,'after unchanged ten: no naturally published unambiguous, scoped, eligible unknown')
                choice,old=pair
                event=fixture.turn('kompus-sequential',10,choice['message'])['event']['id']
                follow=matching(fixture.service(inspect_thought_lineage),choice,looking_for_unknown=False)
                require(len(follow)==1,'no duplicate answer head for this pre-existing question')
                updated,_,roots=follow[0]
                require(updated.id==old.id and updated.version>old.version,'continuation revises the exact prior head')
                require(contains(updated.text,choice['answer_value']) and event in roots,
                        'updated answer is supported by the continuation')
                archived=fixture.service(lambda service:service.source(old.id,section='text',snapshot_id=old.version,
                                                                         limit=12000))
                require(archived['response_complete'] and archived['snapshot_id']==old.version
                        and archived['content']==old.text,'old version still reads unchanged over standard source API')
                print(json.dumps(dict(case='kompus-continuation',target=choice['key'],same_head=True,
                    single_answer=True,prior_version_readable=True,continuation_in_provenance=True)))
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
    ap.add_argument('--case',choices=('kompus','kompus-continuation','progression','all'),default='all')
    ap.add_argument('--check-fixture',action='store_true')
    ap.add_argument('--resume-db',type=Path)
    ap.add_argument('--resume-checkpoint')
    ap.add_argument('--inspect-resume',action='store_true')
    args=ap.parse_args()
    turns,extra=inputs()
    if args.check_fixture:
        print(f'OK: {len(turns)} exact sequential inputs sha256={SOURCE_SHA}')
        return 0
    if args.inspect_resume:
        if not args.resume_db or args.resume_checkpoint:ap.error('inspect requires only --resume-db')
        print(json.dumps(checkpoint(args.resume_db,turns)))
        return 0
    if bool(args.resume_db) != bool(args.resume_checkpoint):ap.error('resume requires database and checkpoint digest')
    if args.resume_db:args.resume_db=args.resume_db.absolute()
    if not args.repo or not args.model:
        ap.error('--repo and --model are required for actual worker run')
    return run(args,turns,extra)

if __name__ == '__main__':
    try:
        sys.exit(main())
    except AssertionError as error:
        print(f'RED: {error}',file=sys.stderr)
        sys.exit(1)
