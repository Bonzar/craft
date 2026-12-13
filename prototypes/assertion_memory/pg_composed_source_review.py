"""Read-only model-call lifecycle for one exact isolated TEST source lane.

This is a private review binding, not a supported runtime launch profile.
"""
from contextlib import closing
from dataclasses import dataclass
import json
import re

from .pg_current_new_worker import _ExactPosting
from .pg_current_source_worker import _PlanningOnlyEngine
from .source_extraction import CanonicalSourceExtractor
from .thought_publication import _one
from .thought_source_policy import event_eligibility

@dataclass(frozen=True)
class ProtectedPGSingleReview:
    schema: str
    connect: object
    read_only_model: object

    def __post_init__(self):
        if (not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',self.schema)
            or not callable(self.connect) or not callable(self.read_only_model)):
            raise ValueError('protected fixture requires explicit TEST-only stage and no-effect model')

    def _do(self,fn,args=()):
        with closing(self.connect()) as db,db.cursor() as c:
            if not db.autocommit:
                raise ValueError('expected exact role connection')
            c.execute(fn,args)
            return c.fetchone()

    def step(self,is_pausing):
        if is_pausing(): return False
        name='"'+self.schema+'"'
        batch=self._do(f'SELECT {name}.next_review_single_source()')[0]
        if batch is None or is_pausing(): return False
        claimed=self._do(f'SELECT * FROM {name}.claim_review_single_source(%s,120)',(batch,))
        if claimed is None:return False
        raw,lease=claimed
        event=dict(raw,metadata=json.loads(raw['metadata']))
        if not event_eligibility(event)['allowed']:
            raise ValueError('technical exclusion outside qualified review')
        engine=_PlanningOnlyEngine(self.read_only_model)
        drafts=CanonicalSourceExtractor(engine).extract(event,[])
        if len(drafts)>1: raise ValueError('multiple thoughts outside qualified review')
        fingerprint=payload=None
        if drafts:
            draft,bases=drafts[0]
            engine.thoughts=_ExactPosting(raw)
            fingerprint,payload=_one(engine,draft,bases,engine._source_packet(event)[2],None)
        if self._do(f'SELECT {name}.finish_review_single_source(%s,%s,%s,%s,%s)',
                    (batch,event['id'],lease,fingerprint,payload))!=(True,):
            raise ValueError('review attempt lost its exact generation or lease')
        return True
