"""Exact current attributed mixed window, no independent assistant factual acceptance."""
from contextlib import closing
from datetime import datetime,timezone
from hashlib import sha256
import json
import re
from uuid import uuid4

from .capture import RawEvent
from .frozen_single_source import FrozenSingleSource
from .native_assertion_check import checked_source_slot_admission
from .pg_current_new_worker import _ExactPosting
from .pg_current_source_worker import _PlanningOnlyEngine
from .thought_publication import _one
from .thought_store import _json
from .thought_source_policy import event_eligibility


class _ConfirmedPosting:
    """Legacy stock SQL's exact corroboration packet, current _one output shape."""
    def __init__(self,focus,support):
        self.focus,self.support=focus,support

    def publish(self,*,text,question,origin,bases,metadata,thought_id,expected_version):
        if (thought_id is not None or expected_version is not None or question is not None
           or len(bases)!=2 or {b.get('event_id') for b in bases}!={self.focus['id'],self.support['id']}
           or origin['event_id']!=self.focus['id'] or origin['role']!='assistant'):
            raise ValueError('not exactly one independently corroborated assistant draft')
        payload_bases,materials=[],[]
        for origin_row in (self.focus,self.support):
            b,=[item for item in bases if item['event_id']==origin_row['id']]
            if set(b)!={'event_id','span','meaning'}:
                raise ValueError('malformed corroborated basis')
            start,end=b['span']['start'],b['span']['end']
            if (type(start) is not int or type(end) is not int or not 0<=start<end<=len(origin_row['prompt'])
                or origin_row['prompt'][start:end]!=b['meaning'] or b['meaning']!=text):
                raise ValueError('assistant exact prior user grounding missing')
            material=_json({'source':origin_row,'span':b['span'],'text':b['meaning']})
            materials.append(material)
            payload_bases.append(dict(b,content_hash=sha256(material.encode()).hexdigest()))
        payload=_json(dict(id='thought-'+uuid4().hex,version=1,text=text,question=None,origin=origin,
            bases=payload_bases,metadata=metadata,created_at=datetime.now(timezone.utc).isoformat()))
        return _json(materials),payload


def run_attributed_group(connect,schema,batch,cycle,*,diagnostics=None):
    if not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',schema) or not re.fullmatch('[a-f0-9]{64}',batch):
        raise ValueError('explicit protected attributed groups only')
    ns='"'+schema+'"'
    def call(sql,args):
        with closing(connect()) as db,db.cursor() as c:
            if not db.autocommit: raise ValueError('ordinary capture-worker role required')
            c.execute(sql,args);return c.fetchone()
    claim=call(f'SELECT * FROM {ns}.claim_current_attributed_group(%s,120)',(batch,))
    if claim is None:return 'not_claimed'
    raw,token=claim
    user,assistant=[RawEvent(**dict(row,metadata=json.loads(row['metadata']))) for row in raw]
    if [user.metadata['role'],assistant.metadata['role']]!=['user','assistant'] or not all(map(
        lambda row:event_eligibility(row)['allowed'],(user,assistant))):
        raise ValueError('unexpected role-bearing scope')
    def block(reason, phase):
        result='attributed_authority_changed'
        if call(f'SELECT {ns}.block_current_attributed_group(%s,%s,%s,%s)',
                (batch,token,[user.id,assistant.id],reason))==(True,):
            result=reason
        if diagnostics is not None:
            diagnostics.append({'phase':phase,'result':result})
        return result
    engine=_PlanningOnlyEngine(None)
    pins=[]
    try:
        drafts=FrozenSingleSource(engine,cycle).extract_sources((user,assistant),[],arm_dispatch=pins.append)
    except Exception as e:
        from .model import ModelError
        if isinstance(e,ModelError): return block('batch_semantic_no_unsupported','provider_or_source_validation')
        raise
    if len(pins)!=1 or len(drafts[user.id])!=1 or len(drafts[assistant.id])!=1:
        return block('batch_semantic_no_unsupported','draft_cardinality')
    if (checked_source_slot_admission(user,drafts[user.id])!='checked' or
            checked_source_slot_admission(assistant,drafts[assistant.id])!='nonlocal_span'):
        return block('batch_semantic_no_unsupported','source_slot_admission')
    plans=[]
    try:
        sinks=(_ExactPosting(raw[0]),_ConfirmedPosting(raw[1],raw[0]))
        for event,sink in zip((user,assistant),sinks):
            (draft,bases),=drafts[event.id]
            engine.thoughts=sink
            proof,payload=_one(engine,draft,bases,engine._source_packet(event)[2],None)
            plans.append(dict(event_id=event.id,fingerprint=proof,payload=payload))
    except ValueError:
        return block('batch_semantic_no_unsupported','exact_corroboration')
    if call(f'SELECT {ns}.commit_current_attributed_group(%s,%s,%s::jsonb,120)',
            (batch,token,_json(plans)))!=(True,):
        return block('batch_publish_drift_scope_or_material','publication')
    return 'committed'
