"""Exact isolated current-source NEW; the stock launch gate remains closed."""
from contextlib import closing
from datetime import datetime, timezone
import json
from hashlib import sha256
import re
from uuid import uuid4

from .source_extraction import CanonicalSourceExtractor
from .thought_publication import _one
from .thought_source_policy import event_eligibility
from .thought_store import _json
from .pg_current_source_worker import _PlanningOnlyEngine


class _ExactPosting:
    """Current ThoughtPublication adapter accepting one independently verified direct NEW."""
    def __init__(self, raw):
        self.raw=raw

    def publish(self,*,text,question,origin,bases,metadata,thought_id,expected_version):
        if (thought_id is not None or expected_version is not None or question is not None
            or len(bases)!=1 or set(bases[0])!={'event_id','span','meaning'}
            or bases[0]['event_id']!=self.raw['id']):
            raise ValueError('only one directly grounded native NEW is qualified')
        basis=bases[0]; span=basis['span']
        start,end=span['start'],span['end']
        if (type(start) is not int or type(end) is not int or not 0<=start<end<=len(self.raw['prompt'])
            or self.raw['prompt'][start:end]!=basis['meaning']):
            raise ValueError('source basis changed')
        fingerprint=_json({'source':self.raw,'span':span,'text':basis['meaning']})
        payload=_json(dict(id='thought-'+uuid4().hex,version=1,text=text,question=question,origin=origin,
            bases=[dict(basis,content_hash=sha256(fingerprint.encode()).hexdigest())],
            metadata=metadata,created_at=datetime.now(timezone.utc).isoformat()))
        return fingerprint,payload


def run_one(connect,schema,batch,model,*,lease_seconds=120):
    if not re.fullmatch(r'[a-z_][a-z_0-9]{0,62}',schema) or not re.fullmatch(r'[a-f0-9]{64}',batch):
        raise ValueError('exact protected source required')
    with closing(connect()) as db,db.cursor() as c:
        if not db.autocommit: raise ValueError('expected exact role connection')
        c.execute(f'SELECT * FROM "{schema}".claim_current_new_source(%s,%s)',(batch,lease_seconds))
        claim=c.fetchone()
    if claim is None: return 'not_claimed'
    raw,lease=claim
    event=dict(raw,metadata=json.loads(raw['metadata']))
    if not event_eligibility(event)['allowed']:
        raise ValueError('technical exclusion is outside bounded NEW')
    engine=_PlanningOnlyEngine(model)
    drafts=CanonicalSourceExtractor(engine).extract(event,[])
    if len(drafts)!=1: raise ValueError('not exactly one independently verified draft')
    draft,bases=drafts[0]
    engine.thoughts=_ExactPosting(raw)
    fingerprint,payload=_one(engine,draft,bases,engine._source_packet(event)[2],None)
    with closing(connect()) as db,db.cursor() as c:
        c.execute(f'SELECT "{schema}".publish_current_new_source(%s,%s,%s,%s,%s)',
                  (batch,event['id'],lease,fingerprint,payload))
        if c.fetchone()!=(True,):
            raise ValueError('current source changed or lease was lost before NEW')
    return 'committed'
