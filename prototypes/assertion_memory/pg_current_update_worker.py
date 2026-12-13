"""Bounded current prospective UPDATE of one independently stored verified source head."""
from contextlib import closing
from dataclasses import asdict
from datetime import datetime,timezone
from hashlib import sha256
import json,re

from .native_assertion_check import (ClosedCatalog,_source_review_origin, effective_verdict,project_assertion_check)
from .pg_current_source_worker import _PlanningOnlyEngine
from .source_extraction import CanonicalSourceExtractor
from .thought_payload import decode_payload
from .thought_publication import _one
from .thought_store import Thought,_finalize_publication,_publication_material,_json
from .thought_source_policy import event_eligibility


class _VersionSink:
    def __init__(self,raw,prior):
        self.raw,self.prior=raw,prior
    def get(self,k):
        return self.prior if self.prior.id==k else None
    def publish(self,*,text,question,origin,bases,metadata,thought_id,expected_version):
        if ((thought_id,expected_version)!=(self.prior.id,self.prior.version)
            or origin!=self.prior.origin or question is not None or len(bases)!=2
            or bases[1]!=dict(thought_id=self.prior.id,version=self.prior.version)):
            raise ValueError('current sealed UPDATE lineage changed')
        ground=bases[0]
        if set(ground)!={'event_id','span','meaning'} or ground['event_id']!=self.raw['id']:
            raise ValueError('current raw grounding changed')
        span=ground['span'];lo,hi=span['start'],span['end']
        if not 0<=lo<hi<=len(self.raw['prompt']) or self.raw['prompt'][lo:hi]!=ground['meaning']:
            raise ValueError('current raw excerpt changed')
        proofs=[_json(dict(source=self.raw,span=span,text=ground['meaning'])),
                _json(dict(source=asdict(self.prior),span=None,text=self.prior.text))]
        pinned=[dict(basis,content_hash=sha256(proof.encode()).hexdigest())
                for basis,proof in zip(bases,proofs)]
        effect=_finalize_publication(self.prior,thought_id=thought_id,created_at=datetime.now(timezone.utc).isoformat(),
                  material=_publication_material(text=text,question=question,origin=origin,metadata=metadata,pinned=pinned))
        if not effect.changed:raise ValueError('UPDATE must change independently checked meaning')
        return _json(asdict(effect.proposed)),_json(proofs)


def update_one(connect,schema,batch,target,model,main,checker):
    if not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',schema) or not re.fullmatch('[a-f0-9]{64}',batch) or not re.fullmatch('thought-[a-f0-9]{32}',target):
        raise ValueError('exact protected test source and head required')
    ns='"'+schema+'"'
    def call(sql,args):
        with closing(connect()) as db,db.cursor() as c:
            if not db.autocommit:raise ValueError('exact protected worker role required')
            c.execute(sql,args);return c.fetchone()
    def claim():
        return call(f'SELECT * FROM {ns}.claim_current_update(%s,%s)',(batch,target))
    def publish(token,prior,card,proofs):
        return call(f'SELECT {ns}.publish_current_update(%s,%s,%s,%s,%s::jsonb)',
                    (batch,token,prior,card,proofs))==(True,)
    def refresh(token,prior):
        return call(f'SELECT * FROM {ns}.refresh_current_update(%s,%s,%s,%s)',(batch,target,token,prior))
    return run_checked_update(claim,publish,refresh,model,main,checker)


def run_checked_update(claim,publish,refresh,model,main,checker):
    claimed=claim()
    if claimed is None:return 'not_claimed'
    raw,prior_wire,token=claimed
    refreshes=0
    while True:
        prior=Thought(**decode_payload(prior_wire))
        event=dict(raw,metadata=json.loads(raw['metadata']))
        if not event_eligibility(event)['allowed']:raise ValueError('excluded source')
        engine=_PlanningOnlyEngine(model)
        drafts=CanonicalSourceExtractor(engine).extract(event,[])
        if len(drafts)!=1:raise ValueError('exactly one complete current draft required')
        draft,bases=drafts[0]
        if (len(bases)!=1 or bases[0].get('event_id')!=event['id'] or draft.get('event_time') is not None
               or draft['question'] is not None or prior.text==draft['text']):
            raise ValueError('not a complete timeless UPDATE backed by its current source')
        basis=bases[0]
        snapshot=sha256(_json([raw,prior_wire]).encode()).hexdigest()
        catalog=ClosedCatalog([(prior.id,prior.version,prior.text)],
                  [(0,event['id'],event['prompt'],basis['span']['start'],basis['span']['end'])],
                  exact_read_snapshot=snapshot,source_origins={event['id']:_source_review_origin(
                      event['actor'],event['source'],event['metadata'])})
        proposal=main(catalog,draft)
        packet=project_assertion_check(catalog,proposal,draft)
        digest=sha256(_json(packet).encode()).digest()
        result=checker(json.loads(_json(packet)))
        if (proposal['action']!='update' or packet['candidate'] is None or packet['candidate']['thought_id']!=prior.id
           or not effective_verdict(digest,sha256(_json(packet).encode()).digest(),packet['mechanical'],result)):
            return 'checker_refused'
        engine.thoughts=_VersionSink(raw,prior)
        card,proofs=_one(engine,draft,[*bases,engine._basis(prior)],prior.origin,prior)
        if not publish(token,prior_wire,card,proofs):
            refreshed=refresh(token,prior_wire)
            if refreshed is None:return 'publication_refused'
            refreshed_raw,new_prior=refreshed
            if refreshed_raw!=raw:raise ValueError('own raw receipt changed during refresh')
            if refreshes>=2:return 'refresh_deferred'
            refreshes+=1
            prior_wire=new_prior
            continue
        return 'committed'
