"""Exact scoped native no-effects consolidation over admitted source heads."""
from contextlib import closing
from .thought_maintenance import _classify
from .thought_store import Thought,_json
from .thought_payload import decode_payload
from .pg_current_source_worker import _PlanningOnlyEngine
import re

class _FrozenEngine(_PlanningOnlyEngine):
    def __init__(self,model,rows):
        super().__init__(model)
        self.rows=rows
    def retrieve(self,question,explicit_ids=()):
        return list(self.rows.values())
    def question_texts(self,thought):
        return [thought.question] if thought.question else []

def consolidate_exact(connect,schema,key,model):
    if not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',schema) or not re.fullmatch(r'thought-[a-f0-9]{32}',key):
        raise ValueError('exact protected current consolidation required')
    ns='"'+schema+'"'
    def call(sql,args):
        with closing(connect()) as db,db.cursor() as c:
            if not db.autocommit: raise ValueError('ordinary maintenance role required')
            c.execute(sql,args)
            return c.fetchone()
    claim=call(f'SELECT * FROM {ns}.claim_current_consolidation(%s)',(key,))
    if claim is None:return 'not_claimed'
    owner,frontier=claim
    parsed=[Thought(**decode_payload(text)) for text in frontier]
    if not all(row.origin.get('kind')=='source_interpretation' and 'event_id' in row.origin for row in parsed):
        raise ValueError('not a direct source-only consolidation frontier')
    rows={row.id:row for row in parsed}
    response,_,relations,affected,reuse=_classify(_FrozenEngine(model,rows),[rows[key]])
    if relations or affected or reuse is not None or response['question'] is not None:
        raise ValueError('effects are outside the exact no-effect maintenance path')
    if call(f'SELECT {ns}.finish_current_consolidation(%s,%s,%s::jsonb)',(key,owner,_json(frontier)))!=(True,):
        raise ValueError('consolidation frontier changed or lease expired')
    return 'completed'
