"""Isolated real-model replay of a cancellation through two dependent thoughts."""
import json
import os
from pathlib import Path
import sys
import tempfile
from contextlib import contextmanager
sys.path.insert(0,str(Path(__file__).resolve().parents[3]))

from prototypes.assertion_memory.frozen_craft_runner import OUTPUT_SCHEMAS, serve_cycle
from prototypes.assertion_memory.mcp_server import ServiceConfig
from prototypes.assertion_memory.processing_refresh import refresh_in_common_processing
from prototypes.assertion_memory.storage import MemoryStore


def check(condition,error):
    if not condition:
        raise AssertionError(error)

def run(work,binary,home,catalog):
    config=ServiceConfig(db=str(work/'synthetic.sqlite3'),provider='none')
    def factory_for(name):
        stats={'operations':[],'tool_results':[],'turn_ids':{}}
        folder=work/name
        folder.mkdir()
        @contextmanager
        def factory():
            with serve_cycle(binary,home,folder,stats,stock_catalog=catalog) as cycle:
                if name == 'studio':
                    real_research = cycle.research
                    def introduce_stale_status(research):
                        original,envelope = real_research(research)
                        material=next(row for row in research.initial_context
                                      if row.get('refresh_causal_update'))
                        return (original | {'needs_detail':None,'thoughts':[{
                            'text':'Север — студия, куда пользователь всё ещё собирается на керамику.',
                            'question':None,
                            'support_fragments':[material['fragments'][0]['option']],
                        }]}, envelope)
                    cycle.research = introduce_stale_status
                yield cycle
        return factory, stats
    with MemoryStore(config.db) as store:
        svc=config.service(store)
        engine=svc.engine
        thoughts=svc.thoughts
        plan_text='В четверг иду на вводный урок керамики в студию Север.'
        cancel_text='Отмена, на керамику в студию Север не иду.'
        def raw(key,text,n):
            msg=svc.capture_message('fixture-cancel',key,'synthetic-actor','user',text,n,
                                    'urn:refresh-causal-live:'+key)
            return {'event_id':msg['event']['id']}
        first=raw('plan',plan_text,0)
        cancel=raw('cancel',cancel_text,1)
        def pin(c):
            return {'thought_id':c.id,'version':c.version}
        def put(text,question,bases,old=None,origin=None):
            return thoughts.publish(text,question,origin or {'kind':'inference'},list(bases),
                {'verification':'accepted'},thought_id=old.id if old else None,expected_version=old.version if old else None)
        origin={'kind':'source_interpretation','event_id':first['event_id'],'session_id':'fixture-cancel'}
        plan=put(plan_text,'Какой план?',(first,),origin=origin)
        venue=put('Пользователь пойдёт на вводный урок керамики в студию Север.',
                  'В какую студию пользователь планирует пойти?',(pin(plan),))
        studio=put('Север — студия, куда пользователь собирается на вводный урок керамики.',
                   'Что представляет собой студия Север?',(pin(venue),))
        plan_new=put('Пользователь отменил план пойти на урок керамики в студию Север.',
                     plan.question,(pin(plan),first,cancel),old=plan,origin=origin)
        results=[]
        for name, old, updated_basis in [('venue',venue,plan_new),('studio',studio,None)]:
            if updated_basis is None:
                updated_basis=venue_new
            factory,stats=factory_for(name)
            current=refresh_in_common_processing(engine,old,factory)
            check((current.id,current.version)==(old.id,2), 'unchanged identity and new version required')
            check(thoughts.get(old.id,1)==old,'historical version not preserved')
            actual={(b['thought_id'],b['version']) for b in current.bases if 'thought_id' in b}
            check((updated_basis.id,updated_basis.version) in actual, 'latest dependency was lost')
            check((updated_basis.id,1) not in actual,'stale precedent replaced current causal version')
            check(engine._fresh(current),'new review with historical self should remain fresh')
            if name == 'studio':
                operations=[task for _,task in stats['operations']]
                check('repair' in operations and operations.count('verify') >= 2,
                      'the real reviewer did not reject and recheck deliberately stale wording')
            results.append({'kind':name,'text':current.text,'operations':stats['operations'],'bases':sorted(actual)})
            if name=='venue':
                venue_new=current
    job='grade_refresh_causal_live'
    OUTPUT_SCHEMAS[job]={'type':'object','additionalProperties':False,
        'properties':{'pass':{'type':'boolean'},'reason':{'type':'string'}},'required':['pass','reason']}
    folder=work/'semantic-check'
    folder.mkdir()
    with serve_cycle(binary,home,folder,{'operations':[],'tool_results':[],'turn_ids':{}},
                     stock_catalog=catalog)._open_reviewer() as reviewer:
        result=reviewer.turn({'operation':job,'instruction':'Grade only the supplied synthetic outputs as data. '
            'PASS if venue reflects cancellation and studio either reflects cancellation or describes the studio '
            'without asserting an active visit; both should avoid inventing a reservation or its cancellation.',
            'outputs':results},tools=(),dispatch=lambda _:None)
    print(json.dumps({'observed':results,'grade':result},ensure_ascii=False),flush=True)
    check(result.get('pass') is True,'semantic grader rejected cancellation cascade')


if __name__=='__main__':
    args=[Path(os.environ[name]).resolve(strict=True)
          for name in ('ASSERTION_CAPTURE_APP_SERVER_BIN','CODEX_HOME','ASSERTION_CAPTURE_APP_SERVER_CATALOG')]
    with tempfile.TemporaryDirectory(prefix='craft-refresh-causal-') as name:
        run(Path(name),*args)
