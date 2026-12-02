"""Live regression: an observation refinement must not erase the unchanged clause."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from run import DEFAULT_REPO, depends_on_event, drain, emit, require

TURNS=(
 ('user','Слушай, у кофемолки «Искра» какая-то фигня: утром на делении 4 помол нормальный, а вечером на том же делении крупный. Это я про мою, не про модель вообще.'),
 ('assistant','Ты менял зёрна или деление между прогонами?'),
 ('user','Зёрна не менял. Вечером вынимал и ставил обратно верхний жернов, вот единственное отличие.'),
 ('assistant','Могу предложить причины и проверку, но причину пока не знаем.'),
 ('user','А, уточню: крупный помол получился один раз, а не каждый вечер. После повторной установки жернова ещё не проверял.'),
)
S='dialogue-eval-coffee-retain-unchanged'
MORNING=re.compile(r'утр',re.I)
NORMAL=re.compile(r'нормальн|обычн|как обычно|без отклонений',re.I)
COARSE=re.compile(r'крупн',re.I)
SINGLE=re.compile(r'один раз|однократн|единичн|однажды|лишь раз|только раз',re.I)

async def live(repo,work,timeout):
    from prototypes.assertion_memory.capture_app_server_entry import configured_capture_cycle
    from prototypes.assertion_memory.mcp_server import ServiceConfig,_query_with_connection
    from prototypes.assertion_memory.query_jobs import QueryJobs
    from prototypes.assertion_memory.storage import MemoryStore
    db=str(work/'refinement.sqlite3')
    cfg=ServiceConfig(db=db,provider='codex',model='gpt-6.2-sol',source_workers=1,worker_idle_seconds=.2,
                      processing_session_ids=(S,),capture_app_server_roles=True)
    require('ASSERTION_MEMORY_LOCAL_CAPTURE_QUERY_SESSION' not in os.environ,'obsolete local queue enabled')
    with MemoryStore(db) as storage:
        cfg.service(storage)
    factory=configured_capture_cycle(cfg)
    def question(*,source_event_id=None,**kwargs):
        return _query_with_connection(cfg,capture_bound=source_event_id is not None,
                                      source_event_id=source_event_id,capture_query_cycle=factory,**kwargs)
    original=None
    async with QueryJobs(db,question,lambda **_:None,workers=1).lifespan():
        for i,(role,text) in enumerate(TURNS):
            with MemoryStore(db) as storage:
                svc=cfg.service(storage)
                receipt=svc.capture_message(S,f'{S}-{i}',f'synthetic-eval-{role}',role,text,i,
                                            f'urn:assertion-memory-eval:{S}:{i}',S,timezone='Europe/Moscow')
            event=receipt['event']['id']
            await drain(cfg,repo,work,event,timeout)
            with MemoryStore(db) as storage:
                thoughts=cfg.service(storage).thoughts
                if i==0:
                    candidates=[t for t in thoughts.list_thoughts() if t.origin.get('event_id')==event
                                and all(p.search(t.text) for p in (MORNING,NORMAL,COARSE))]
                    require(len(candidates)==1,'baseline combined observation absent or ambiguous')
                    original=candidates[0]
                if i==len(TURNS)-2:
                    before=thoughts.get(original.id)
                    require(before is not None and MORNING.search(before.text) and NORMAL.search(before.text),
                            'morning observation was already lost before the final refinement')
                if i==len(TURNS)-1:
                    after=thoughts.get(original.id)
                    require(after and after.version==before.version+1 and thoughts.get(before.id,before.version)==before,
                            'refinement did not advance the same card while retaining history')
                    require(all(p.search(after.text) for p in (MORNING,NORMAL,COARSE,SINGLE)),
                            'version lost the normal morning or the one-off coarse evening')
                    require(depends_on_event(thoughts,after,event),'updated card lacks new-source provenance')
                    emit('pass',case=S,thought_id=after.id,version=after.version,turns=len(TURNS))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo',type=Path,default=DEFAULT_REPO)
    p.add_argument('--turn-timeout',type=float,default=600)
    a=p.parse_args()
    repo=a.repo.resolve(strict=True)
    sys.path.insert(0,str(repo))
    with TemporaryDirectory(prefix='craft-refinement-live-') as d:
        try:
            asyncio.run(live(repo,Path(d),a.turn_timeout))
        except Exception as error:
            emit('fail',case=S,error=str(error));return 1
    return 0

if __name__=='__main__':
    raise SystemExit(main())
