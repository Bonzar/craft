"""Protected current Base source semantics for a narrow independent PG test lane.

No new route, no write credentials, no isolated inference substitute, and no
attachment to normal launch. Only verified empty completion is supported.
"""
from contextlib import closing
import json
import re
from .thought_engine import ThoughtEngine
from .source_extraction import CanonicalSourceExtractor
from .thought_source_policy import event_eligibility


class _PlanningOnlyEngine(ThoughtEngine):
    """Current semantic engine methods with no authority to initialize/write a store."""
    def __init__(self, model):
        self.model, self.gateway, self.trace = model, None, None
        self.thoughts, self.store = None, None


def run_one(connect, schema, batch, model):
    if not re.fullmatch(r'[a-z_][a-z_0-9]{0,62}',schema) or not re.fullmatch(r'[a-f0-9]{64}',batch):
        raise ValueError('exact protected source required')
    with closing(connect()) as db,db.cursor() as c:
        if not db.autocommit:
            raise ValueError('expected exact role connection')
        c.execute(f'SELECT * FROM "{schema}".claim_current_empty_source(%s,120)',(batch,))
        claim=c.fetchone()
    if claim is None: return 'not_claimed'
    event,lease=claim
    event['metadata']=json.loads(event['metadata'])
    if not event_eligibility(event)['allowed']:
        raise ValueError('technical exclusion is not empty semantic completion')
    drafts=CanonicalSourceExtractor(_PlanningOnlyEngine(model)).extract(event,[])
    if drafts:
        raise ValueError('verified nonempty publication is outside this bounded worker')
    with closing(connect()) as db,db.cursor() as c:
        c.execute(f'SELECT "{schema}".finish_current_empty_source(%s,%s,%s)',
                  (batch,event['id'],lease))
        if c.fetchone()!=(True,):
            raise ValueError('current source changed or lease was lost before completion')
    return 'completed'
