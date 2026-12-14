"""Craft component adapters for portable_harness; synthetic fixtures only."""
import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from portable_harness import Check, judge_request, load_cases, parse_judgment, run_trial, summary

FIXTURE = Path(__file__).with_name('cases.json')


def actual_code_checks(case, observed):
    inputs, items = case['input'], observed.get('items')
    valid = type(items) is list and all(type(x) is dict for x in items)
    yield Check('code', 'artifact_shape', valid)
    if not valid:
        return
    if inputs['component'] == 'followup':
        thought = inputs['thought']
        fields = all(isinstance(x.get('question'), str) and x['question'].strip()
                     and isinstance(x.get('basis'), str) and x['basis'].strip() and x['basis'] in thought
                     for x in items)
        yield Check('code', 'exact_grounding_spans', bool(fields))
    else:
        yield Check('code','exact_source_provenance',
                    all(x.get('has_current_basis') is True for x in items))
    for name, expected in case.get('fields',{}).items():
        if name == 'count':
            ok=len(items)==expected
        elif name == 'event_date':
            ok=any((x.get('event_time') or {}).get('date')==expected for x in items)
        elif name == 'no_exact_time':
            dated=[x['event_time'] for x in items if x.get('event_time')]
            ok=bool(dated) and all(x.get('time') is None for x in dated)
        elif name == 'part_of_day':
            # Examples mark semantic wording separately; only normalized field values are asserted here.
            ok=any((x.get('event_time') or {}).get('part_of_day') in expected for x in items)
        else:
            raise ValueError('unknown deterministic field')
        yield Check('code',name,ok)


def baseline_stats():
    return {'operations': [], 'turn_ids': {}, 'tool_results': []}


def make_runtime(binary, home, catalog, work, stats):
    from prototypes.assertion_memory.frozen_craft_runner import serve_cycle
    return serve_cycle(binary, home, work, stats, stock_catalog=catalog)


def build_actual(inputs, binary, home, catalog):
    with TemporaryDirectory(prefix='craft-eval-component-') as directory:
        work=Path(directory)
        stats=baseline_stats()
        factory=lambda: make_runtime(binary,home,catalog,work,stats)
        if inputs['component']=='followup':
            with factory() as cycle:
                rows=cycle.followup_questions([inputs['thought']])[0]['questions']
            if stats['tool_results']:
                raise RuntimeError('follow-up component called a tool')
        elif inputs['component']=='extract':
            from prototypes.assertion_memory.frozen_single_source import FrozenSingleSource
            from prototypes.assertion_memory.mcp_server import ServiceConfig
            from prototypes.assertion_memory.storage import MemoryStore
            db=str(work/'component.sqlite3')
            cfg=ServiceConfig(db=db,provider='codex',model='gpt-6.2-sol')
            with MemoryStore(db) as store:
                service=cfg.service(store)
                events=[]
                for pos, item in enumerate([*inputs.get('context',[]),inputs['message']]):
                    role=item.get('role','user')
                    packet=service.capture_message('semantic-eval',f'message-{pos}',f'synthetic-eval-{role}',
                        role,item['text'],pos,f'urn:assertion-memory-eval:semantic-eval:{pos}', 'semantic-eval',
                        source_message_at=item.get('at'),timezone=item.get('timezone'))
                    raw=service.queue.get_event(packet['event']['id'])
                    if raw is None:
                        raise RuntimeError('missing fixture event')
                    events.append(raw)
                target=events[-1]
                adapter=FrozenSingleSource(service.engine,factory)
                rows=[dict(draft,has_current_basis=any(b.get('event_id')==target.id for b in bases))
                    for draft,bases in adapter.extract(target,events[:-1],arm_dispatch=lambda _:None)]
        else:
            raise ValueError('unknown component')
        return {'items':rows,'component_model':'gpt-6.2-sol','model_turns':len(stats['operations'])}


def make_semantic_judge(binary, home, catalog):
    def judge(case, observed):
        # Separate ephemeral reviewer transport, no available tools, never the product's reviewer verdict.
        with TemporaryDirectory(prefix='craft-eval-judge-') as directory:
            stats=baseline_stats()
            runtime=make_runtime(binary,home,catalog,Path(directory),stats)
            with runtime._open_reviewer() as grading_session:
                answer=grading_session.turn(judge_request(case, {'items':observed['items']}),
                    tools=(),dispatch=lambda _: {'error':{'code':-32602,'message':'No tools'}})
            if stats['tool_results']:
                raise RuntimeError('independent judge tried to call a tool')
        return parse_judgment(case,observed,answer)
    return judge


def emit(data):
    print(json.dumps(data,ensure_ascii=False,sort_keys=True),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--fixture',type=Path,default=FIXTURE)
    p.add_argument('--case',action='append',default=[])
    p.add_argument('--component',choices=['extract','followup'])
    p.add_argument('--repeat',type=int,default=3)
    p.add_argument('--infra-retries',type=int,default=1)
    p.add_argument('--validate-fixtures',action='store_true')
    p.add_argument('--calibrate',action='store_true')
    p.add_argument('--codex',type=Path)
    p.add_argument('--approved-clean-codex-home',type=Path)
    p.add_argument('--stock-catalog',type=Path)
    a=p.parse_args()
    all_cases=load_cases(a.fixture)
    cases=[c for c in all_cases if (not a.case or c['id'] in a.case)
           and (not a.component or c['input']['component']==a.component)]
    if not cases or set(a.case)-{c['id'] for c in cases} or not 1<=a.repeat<=100 or not 0<=a.infra_retries<=3:
        p.error('unknown case, no selected cases, or invalid trial count')
    if a.validate_fixtures:
        emit({'mode':'validate-fixtures','cases':len(cases),'model_calls':0})
        return 0
    if not all((a.codex,a.approved_clean_codex_home,a.stock_catalog)):
        p.error('use an existing approved isolated App Server profile and stock catalog')
    binary,home,catalog=[path.resolve(strict=True) for path in
                         (a.codex,a.approved_clean_codex_home,a.stock_catalog)]
    judge=make_semantic_judge(binary,home,catalog)
    records=[]
    emit({'mode':'calibration' if a.calibrate else 'live-components','repeat':a.repeat,
          'fixture_sha256':hashlib.sha256(a.fixture.read_bytes()).hexdigest(),
          'rubric_harness_sha256':hashlib.sha256(Path(__file__).with_name('portable_harness.py').read_bytes()).hexdigest(),
          'generator_model':'gpt-6.2-sol','judge_model':'gpt-6.2-sol','separate_judge_context':True})
    for c in cases:
        for i in range(1,a.repeat+1):
            if a.calibrate:
                for variant in c.get('calibration',[]):
                    data=run_trial(c,i,lambda _:None,[('semantic',judge)],
                                   fixture={'items':variant['items']},retries=a.infra_retries)
                    observed={v['name']:v['passed'] for v in data.get('checks',[])}
                    data['calibration_variant']=variant['id']
                    data['judgment_status']=data['status']
                    if data['status']!='ERROR':
                        data['status']='PASS' if observed==variant['expected'] else 'FAIL'
                    records.append(data);emit(data)
            else:
                data=run_trial(c,i,lambda source:build_actual(source,binary,home,catalog),
                               [('code',actual_code_checks),('semantic',judge)],retries=a.infra_retries)
                records.append(data);emit(data)
    if not records:
        p.error('selected cases have no calibration variants')
    report=summary(records);emit({'summary':report})
    return int(bool(report['FAIL'] or report['ERROR']))

if __name__=='__main__':
    raise SystemExit(main())
