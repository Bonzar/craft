"""Current applicability on an exact PostgreSQL owned, immutable frontier."""
from contextlib import closing
import json
import re
from .pg_current_source_worker import _PlanningOnlyEngine
from .thought_store import Thought
from .thought_payload import decode_payload
from .thought_source_policy import event_eligibility


class _Questions:
    def __init__(self,rows):
        self.rows=rows
    def questions(self,thought):
        out=[thought.question] if thought.question else []
        for proof in self.rows[(thought.id,thought.version)]:
            if proof.get('kind')=='answer_receipt' and isinstance(proof.get('asked'),str) and proof['asked'] not in out:
                out.append(proof['asked'])
        return out


def run_exact_query(connect,schema,job,model):
    if not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',schema) or not re.fullmatch('[0-9a-f]{32}',job):
        raise ValueError('protected exact job required')
    name='"'+schema+'"'
    def get(statement,args,all_rows=False):
        with closing(connect()) as db,db.cursor() as c:
            if not db.autocommit: raise ValueError('exact bound query role required')
            c.execute(statement,args)
            return c.fetchall() if all_rows else c.fetchone()
    claimed=get(f'SELECT * FROM {name}.claim_ready_resolved_capture_query(%s,120)',(job,))
    if claimed is None:return 'not_claimed'
    token,arguments=claimed
    args=json.loads(arguments)
    rows=get(f'SELECT * FROM {name}.freeze_resolved_capture_query(%s,%s)',(job,token),True)
    if not 1<=len(rows)<=16:raise ValueError('exact full query frontier required')
    options={}; labels={}; completed_without_head=set(); supported_corrections=set()
    for event,ordinal,payload,proofs in rows:
        if not event_eligibility(event)['allowed']:
            raise ValueError('scope includes unsupported candidate or proof')
        if payload is None:
            completed_without_head.add(event['id']);continue
        thought=Thought(**decode_payload(payload))
        if not thought.bases or thought.origin.get('kind')!='source_interpretation' or thought.origin.get('event_id')!=event['id']:
            raise ValueError('no exact direct current thought candidate')
        if thought.version==2 and len(thought.bases)==2 and thought.bases[1].get('thought_id')==thought.id and thought.bases[1].get('version')==1:
            supported_corrections.add(thought.bases[0]['event_id'])
        options[(thought.id,thought.version)]=(thought,payload)
        labels[(thought.id,thought.version)]=proofs
    if not supported_corrections <= completed_without_head:raise ValueError('correction evidence is outside the scoped frontier')
    engine=_PlanningOnlyEngine(model)
    engine.thoughts=_Questions(labels)
    ready=[]
    for key,(thought,payload) in options.items():
        review=engine._applicable(args['query'],thought)
        if review['verdict']=='ready':
            ready.append((key,payload))
    if len(ready)!=1:
        raise ValueError('exact reuse requires one independently approved existing thought')
    ((identity,_version),payload),=ready
    if get(f'SELECT {name}.reuse_resolved_capture_answer(%s,%s,%s,%s,%s,%s)',
           (job,token,identity,payload,args['query'].strip(),'[]'))!=(True,):
        raise ValueError('query evidence or lease changed before exact reuse')
    return 'completed'
