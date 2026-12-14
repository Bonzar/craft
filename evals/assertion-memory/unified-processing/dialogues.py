"""Run focused dialogue regressions on the ordinary, isolated live Base runner."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from run import DEFAULT_REPO, depends_on_event, drain, emit, require, sha

FIXTURE = Path(__file__).with_name('dialogue-cases.json')
CANCELLED = re.compile(r'отмен[а-яё]*|больше не планир[а-яё]*|не (?:пойд|прид)[а-яё]*', re.I)
NOT_CANCELLED = re.compile(r'не отмен[а-яё]*|(?:отмена|отмену) не подтвержд', re.I)
VISIT = re.compile(r'керамик|студи[яиюе] .Север', re.I)
RESEARCH = 'research-only'
CANCEL = 'cancel-plan'
IMPLEMENTED = {
    RESEARCH: {'exact-long-input-retained', 'research-request-does-not-become-fact',
               'illustrative-framing-produces-no-children',
               'negative-scope-confirmation-produces-no-children'},
    CANCEL: {'actual-plan-created', 'brief-cancellation-targets-existing-plan',
             'same-card-new-version-and-history', 'current-answer-reflects-cancellation'},
}

def cancelled(text):
    return bool(CANCELLED.search(text) and not NOT_CANCELLED.search(text))

def load_cases():
    data = json.loads(FIXTURE.read_text(encoding='utf-8'))
    require(len(data) == 10 and sum(len(c['turns']) for c in data.values()) == 42,
            'dialogue corpus must preserve 10 cases and 42 original turns')
    ids = [n for case in data.values() for n in case['named_checks']]
    require(len(ids) == len(set(ids)), 'duplicate check identifiers')
    for name, checks in IMPLEMENTED.items():
        require(checks <= set(data[name]['named_checks']), 'implemented check missing from coverage inventory')
    return data

def count_event_questions(store, event_id):
    with store.transaction() as db:
        return db.execute("SELECT count(*) FROM memory_interactive_queries "
                          "WHERE json_extract(arguments,'$.source_event_id')=?",
                          (event_id,)).fetchone()[0]

def pass_check(name, **evidence):
    emit('check_pass', check=name, **evidence)

async def live(case_id, case, args, work):
    from prototypes.assertion_memory.capture_app_server_entry import configured_capture_cycle
    from prototypes.assertion_memory.mcp_server import ServiceConfig, _query_with_connection
    from prototypes.assertion_memory.query_jobs import QueryJobs
    from prototypes.assertion_memory.storage import MemoryStore

    session = 'dialogue-eval-' + case_id
    path = str(work / 'synthetic.sqlite3')
    config = ServiceConfig(db=path, provider='codex', model='gpt-6.2-sol',
                           source_workers=1, worker_idle_seconds=.2,
                           processing_session_ids=(session,), capture_app_server_roles=True)
    require('ASSERTION_MEMORY_LOCAL_CAPTURE_QUERY_SESSION' not in os.environ,
            'obsolete comparison query route is incompatible with the live model eval')
    with MemoryStore(path) as store:
        config.service(store)
    cycle = configured_capture_cycle(config)

    def run_question(*, source_event_id=None, **kwargs):
        return _query_with_connection(config, capture_bound=source_event_id is not None,
                                      capture_query_cycle=cycle, source_event_id=source_event_id, **kwargs)

    jobs = QueryJobs(path, run_question, lambda **_: None, workers=1)
    first = None
    prior = None
    async with jobs.lifespan():
        for i, turn in enumerate(case['turns']):
            role, body = turn['role'], turn['text']
            message = f'{session}-{i:02}'
            with MemoryStore(path) as store:
                service = config.service(store)
                ack = service.capture_message(
                    session, message, 'synthetic-eval-'+role, role, body, i,
                    f'urn:assertion-memory-eval:{session}:{i}', session,
                    timezone='Europe/Moscow', source_message_at=turn.get('source_message_at'),
                )
            event_id = ack['event']['id']
            if first is None:
                first = event_id
            emit('queued', case=case_id, turn=i+1, event_id=event_id, digest=sha(body.encode('utf-8')))
            await drain(config, args.repo, work, event_id, args.turn_timeout)
            with MemoryStore(path) as store:
                service = config.service(store)
                thoughts = service.thoughts
                if case_id == RESEARCH:
                    raw = service.queue.get_event(event_id)
                    require(raw is not None and raw.prompt == body, 'source bytes differ from the fixture')
                    if i == 0:
                        pass_check('exact-long-input-retained', event_id=event_id)
                    check = ('research-request-does-not-become-fact',
                             'illustrative-framing-produces-no-children',
                             'negative-scope-confirmation-produces-no-children')[i]
                    require(not thoughts.list_thoughts() and not count_event_questions(store,event_id),
                            f'{check}: conversation framing created a thought or automatic question')
                    pass_check(check, event_id=event_id)
                elif i == 0:
                    found = [t for t in thoughts.list_thoughts() if VISIT.search(t.text)
                             and t.origin.get('event_id') == first and not cancelled(t.text)]
                    require(len(found)==1 and found[0].version==1, 'missing or ambiguous original real plan')
                    prior = found[0]
                    pass_check('actual-plan-created', thought_id=prior.id)
                else:
                    current = thoughts.get(prior.id)
                    require(current is not None and cancelled(current.text)
                            and depends_on_event(thoughts,current,event_id),
                            'short cancellation did not update the original plan with its new provenance')
                    pass_check('brief-cancellation-targets-existing-plan', thought_id=current.id)
                    require(current.version==2 and thoughts.get(prior.id,1)==prior,
                            'cancellation lost the original plan or changed the card identity')
                    pass_check('same-card-new-version-and-history', version=current.version)
        if case_id == CANCEL:
            deadline = monotonic() + args.turn_timeout
            result = await jobs(query='Я всё ещё собираюсь на урок керамики в студию «Север»?',
                                scope=session, request_session_id=session,
                                query_request_id=session+'-control')
            while result.get('query_state') in ('queued','running'):
                require(monotonic()<deadline, 'control question timed out')
                await asyncio.sleep(.2)
                result = await jobs(query_job_id=result['query_job_id'])
            require(result.get('query_state')=='completed' and result.get('answer_accepted') is True
                    and cancelled(result.get('answer') or ''), 'current answer did not reflect cancellation')
            pass_check('current-answer-reflects-cancellation', query_job_id=result.get('query_job_id'))
    emit('subset_pass', case=case_id, mode='live-stock-app-server',
         implemented=sorted(IMPLEMENTED[case_id]), full_acceptance=False)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo', type=Path, default=DEFAULT_REPO)
    p.add_argument('--case', choices=sorted(IMPLEMENTED))
    p.add_argument('--coverage', action='store_true')
    p.add_argument('--turn-timeout', type=float, default=600)
    args=p.parse_args()
    cases=load_cases()
    if args.coverage:
        for name, case in cases.items():
            known = IMPLEMENTED.get(name, set())
            emit('coverage', case=name, turns=len(case['turns']), implemented=sorted(known),
                 missing=sorted(set(case['named_checks']) - known))
        return 0
    if not args.case:
        p.error('choose --case or --coverage')
    require(0 < args.turn_timeout <= 7200, 'invalid turn timeout')
    args.repo=args.repo.resolve(strict=True)
    sys.path.insert(0,str(args.repo))
    with TemporaryDirectory(prefix='craft-dialogue-eval-') as work:
        try:
            asyncio.run(live(args.case,cases[args.case],args,Path(work)))
        except Exception as failure:
            emit('fail', case=args.case, error=f'{type(failure).__name__}: {failure}', full_acceptance=False)
            return 1
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
