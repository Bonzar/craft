"""Live regression: source-local calendar dates survive extraction and do not collapse."""
import argparse
import asyncio
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from run import DEFAULT_REPO, drain, emit, require

SESSION = 'dialogue-eval-origin-calendar'
TURN = (
    ('Утром на моей кофемолке «Искра» на делении 4 помол оказался слишком мелким.',
     '2026-12-02T15:10:00+00:00', '2026-12-02'),
    ('Утром на той же кофемолке «Искра» на делении 4 помол оказался слишком крупным.',
     '2026-12-03T15:10:00+00:00', '2026-12-03'),
    ('Во вторник этой недели после обеда я разобрал и почистил кофемолку «Искра».',
     '2026-12-04T10:00:00+00:00', '2026-12-01'),
    ('По утрам я обычно пью кофе после завтрака.',
     '2026-12-04T11:00:00+00:00', None),
)

async def live(repo, work, timeout):
    from prototypes.assertion_memory.browser_api.providers.canonical_thoughts import capture
    from prototypes.assertion_memory.capture_app_server_entry import configured_capture_cycle
    from prototypes.assertion_memory.mcp_server import ServiceConfig, _query_with_connection
    from prototypes.assertion_memory.query_jobs import QueryJobs
    from prototypes.assertion_memory.storage import MemoryStore

    scope=SESSION
    db_path=str(work/'date-only.sqlite3')
    cfg=ServiceConfig(db=db_path, provider='codex', model='gpt-6.2-sol', source_workers=1,
                      worker_idle_seconds=.2, processing_session_ids=(scope,),
                      capture_app_server_roles=True)
    require('ASSERTION_MEMORY_LOCAL_CAPTURE_QUERY_SESSION' not in os.environ, 'obsolete lane is enabled')
    with MemoryStore(db_path) as store:
        cfg.service(store)
    cycle=configured_capture_cycle(cfg)

    def question(*, source_event_id=None, **args):
        return _query_with_connection(cfg,capture_bound=source_event_id is not None,
                                      source_event_id=source_event_id,capture_query_cycle=cycle,**args)

    tested={}
    jobs=QueryJobs(db_path,question,lambda **_: None,workers=1)
    async with jobs.lifespan():
        for i,(text,stamp,day) in enumerate(TURN):
            with MemoryStore(db_path) as store:
                service=cfg.service(store)
                receipt=service.capture_message(scope,f'{scope}-{i}', 'synthetic-eval-user','user',
                    text,i,f'urn:assertion-memory-eval:{scope}:{i}',scope,
                    source_message_at=stamp,timezone='Europe/Moscow')
            event=receipt['event']['id']
            await drain(cfg,repo,work,event,timeout)
            with MemoryStore(db_path) as store:
                service=cfg.service(store)
                rows=[t for t in service.thoughts.list_thoughts()
                      if t.origin.get('event_id')==event and t.origin.get('kind')=='source_interpretation']
                require(rows,f'turn {i+1}: no current source thought')
                if day:
                    rows=[t for t in rows if t.metadata.get('event_time',{}).get('date')==day]
                    require(rows,f'turn {i+1}: wrong or missing calendar day')
                else:
                    require(all(not t.metadata.get('event_time') for t in rows),
                            'habitual statement was assigned one specific day')
                graph={n['thought_ref']['thought_id']:n for n in capture(Path(db_path),'assertion-memory')['nodes']}
                require(all(graph[t.id]['valid_at']==day for t in rows),'graph day differs from the persisted day')
                require(all(service.thoughts.get(card).metadata.get('event_time',{}).get('date')==previous
                            for card,previous in tested.items()), 'a different day changed a previous calendar fact')
                if day:
                    for t in rows:
                        require(t.id not in tested,'two different events unexpectedly reused a card')
                        tested[t.id]=day
                emit('check_pass',case='origin-calendar',turn=i+1,event_id=event,expected_day=day)
        for day,yes,no in (('2','мелк','крупн'),('3','крупн','мелк')):
            result=await jobs(query=f'Каким оказался помол моей кофемолки «Искра» утром {day} декабря 2026?',
                              scope=scope,request_session_id=scope,query_request_id=scope+'-control-'+day)
            deadline=monotonic()+timeout
            while result.get('query_state') in ('queued','running'):
                require(monotonic()<deadline,'calendar control question timed out')
                await asyncio.sleep(.2)
                result=await jobs(query_job_id=result['query_job_id'])
            answer=(result.get('answer') or '').casefold()
            require(result.get('query_state')=='completed' and result.get('answer_accepted') is True
                    and yes in answer and no not in answer, f'wrong observation for December {day}')
            emit('check_pass',case='origin-calendar',expected_day='2026-12-0'+day,
                 query_job_id=result.get('query_job_id'))
    emit('pass',case='origin-calendar',model='gpt-6.2-sol',turns=len(TURN),control_questions=2)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo',type=Path,default=DEFAULT_REPO)
    p.add_argument('--turn-timeout',type=float,default=600)
    a=p.parse_args()
    sys.path.insert(0,str(a.repo.resolve(strict=True)))
    with TemporaryDirectory(prefix='craft-calendar-live-') as work:
        try:
            asyncio.run(live(a.repo.resolve(),Path(work),a.turn_timeout))
        except Exception as e:
            emit('fail',case='origin-calendar',error=f'{type(e).__name__}: {e}')
            return 1
    return 0

if __name__=='__main__':
    raise SystemExit(main())
