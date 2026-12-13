"""Exact quote REPEAT bound to one independently approved current head."""
from contextlib import closing
from hashlib import sha256
import json,re
from .native_assertion_check import ClosedCatalog,_source_review_origin,effective_verdict,project_assertion_check
from .pg_current_source_worker import _PlanningOnlyEngine
from .source_extraction import CanonicalSourceExtractor
from .thought_payload import decode_payload
from .thought_source_policy import event_eligibility
from .thought_store import Thought,_json


def repeat_one(connect,schema,batch,target,model,main,checker):
    if not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',schema) or not re.fullmatch('[a-f0-9]{64}',batch) or not re.fullmatch('thought-[a-f0-9]{32}',target):
        raise ValueError('exact protected test source and head required')
    ns='"'+schema+'"'
    def call(sql,args):
        with closing(connect()) as db,db.cursor() as c:
            if not db.autocommit:raise ValueError('exact protected worker role required')
            c.execute(sql,args);return c.fetchone()
    claim=call(f'SELECT * FROM {ns}.claim_current_update(%s,%s)',(batch,target))
    if claim is None:return 'not_claimed'
    raw,prior_wire,token=claim
    prior=Thought(**decode_payload(prior_wire));event=dict(raw,metadata=json.loads(raw['metadata']))
    if not event_eligibility(event)['allowed']:raise ValueError('excluded source')
    engine=_PlanningOnlyEngine(model)
    drafts=CanonicalSourceExtractor(engine).extract(event,[])
    if len(drafts)!=1:raise ValueError('exact repeated draft required')
    draft,bases=drafts[0]
    if (len(bases)!=1 or draft['question'] is not None or draft.get('event_time') is not None
        or draft['text']!=prior.text or bases[0].get('event_id')!=event['id'] or bases[0].get('meaning')!=prior.text):
        raise ValueError('bounded REPEAT is exact already approved meaning')
    b=bases[0];span=b['span']
    catalog=ClosedCatalog([(prior.id,prior.version,prior.text)],
              [(0,event['id'],event['prompt'],span['start'],span['end'])],
              exact_read_snapshot=sha256(_json([raw,prior_wire]).encode()).hexdigest(),
              source_origins={event['id']:_source_review_origin(event['actor'],event['source'],event['metadata'])})
    proposal=main(catalog,draft);packet=project_assertion_check(catalog,proposal,draft)
    digest=sha256(_json(packet).encode()).digest(); verdict=checker(json.loads(_json(packet)))
    if (proposal['action']!='repeat' or packet['candidate'] is None or packet['candidate']['thought_id']!=prior.id
       or not effective_verdict(digest,sha256(_json(packet).encode()).digest(),packet['mechanical'],verdict)):
        return 'checker_refused'
    if [row['option'] for row in packet['causes']]!=[0]:raise ValueError('exact repeated pin required')
    proof=_json(dict(source=raw,span=span,text=b['meaning']))
    pinned=_json(dict(b,content_hash=sha256(proof.encode()).hexdigest()))
    if call(f'SELECT {ns}.publish_current_repeat(%s,%s,%s,%s,%s)',(batch,token,prior_wire,pinned,proof))!=(True,):
        return 'publication_refused'
    return 'committed'
