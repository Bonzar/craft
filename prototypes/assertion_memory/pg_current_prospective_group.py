"""Current frozen whole-window path for authorized isolated TEST direct-source NEW."""
from contextlib import closing
from hashlib import sha256
import json
import re

from .capture import RawEvent
from .frozen_single_source import FrozenSingleSource
from .native_assertion_check import (ClosedCatalog,_source_review_origin,
                                     project_assertion_check,effective_verdict,decode_verdict)
from .pg_current_new_worker import _ExactPosting
from .pg_current_source_worker import _PlanningOnlyEngine
from .thought_publication import _one
from .thought_source_policy import event_eligibility
from .thought_store import _json, Thought
from .thought_payload import decode_payload
from .pg_current_update_worker import _VersionSink


def run_prospective_group(connect,schema,batch,cycle,assertion_agents):
    if not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',schema) or not re.fullmatch('[a-f0-9]{64}',batch):
        raise ValueError('explicit protected batch scope required')
    dbname='"'+schema+'"'
    with closing(connect()) as db,db.cursor() as c:
        if not db.autocommit: raise ValueError('exact protected worker required')
        c.execute(f'SELECT * FROM {dbname}.claim_current_group(%s,120)',(batch,))
        claim=c.fetchone()
    if claim is None:return 'not_claimed'
    raw,token=claim
    events=[RawEvent(**dict(e,metadata=json.loads(e['metadata']))) for e in raw]
    if len(events)!=3:raise ValueError('exact three-member contract required')
    if not all(event_eligibility(e)['allowed'] for e in events):
        raise ValueError('technical source exclusion does not enter bounded group')
    def refuse(reason):
        with closing(connect()) as db,db.cursor() as c:
            c.execute(f'SELECT {dbname}.block_current_group(%s,%s,%s,%s)',
                      (batch,token,[event.id for event in events],reason))
            if c.fetchone()!=(True,):raise ValueError('whole native group refusal lost its exact lease')
        raise ValueError(reason)
    engine=_PlanningOnlyEngine(None)
    packet_pins=[]
    bound=FrozenSingleSource(engine,cycle).extract_sources(events,[],arm_dispatch=packet_pins.append)
    pin,=packet_pins
    plans=[]; prior=None; revision=None
    scope=lambda e:(e.actor,e.source,e.session_id,e.scope)
    for event,raw_event in zip(events,raw):
        drafts=bound[event.id]
        if len(drafts)>1:
            raise ValueError('not exactly one NEW slot for this member')
        if not drafts:
            plans.append({'event_id':event.id})
            continue
        draft,bases=drafts[0]
        if len(bases)!=1 or bases[0].get('event_id')!=event.id:
            raise ValueError('multi-origin link requires a separate group contract')
        basis=bases[0]
        visible=prior is not None and scope(event)==scope(events[0])
        local=[(prior.id,prior.version,prior.text)] if visible else []
        catalog=ClosedCatalog(local,[(0,event.id,event.prompt,basis['span']['start'],basis['span']['end'])],
             exact_read_snapshot=pin,source_origins={event.id:_source_review_origin(event.actor,event.source,event.metadata)})
        main,checker=assertion_agents
        review=dict(draft,_prospective_update_ids=(prior.id,)) if visible else draft
        proposal=main(catalog,review)
        packet=project_assertion_check(catalog,proposal,review)
        frozen=sha256(_json(packet).encode()).digest()
        answer=checker(json.loads(_json(packet)))
        current=sha256(_json(packet).encode()).digest()
        if not effective_verdict(frozen,current,packet['mechanical'],answer):
            yes,reason,_=decode_verdict(answer)
            refuse('batch_semantic_no_'+(reason if not yes else 'unresolved'))
        if proposal['action']=='update':
            if not visible or revision is not None or len(plans)!=1 or packet['candidate']['thought_id']!=prior.id:
                refuse('batch_semantic_no_unresolved')
            engine.thoughts=_VersionSink(raw_event,prior)
            revision=_one(engine,draft,[*bases,engine._basis(prior)],prior.origin,prior)
            prior=Thought(**decode_payload(revision[0]))
            plans.append({'event_id':event.id})
            continue
        if proposal['action']!='new':refuse('batch_semantic_no_unresolved')
        engine.thoughts=_ExactPosting(raw_event)
        fingerprint,payload=_one(engine,draft,bases,engine._source_packet(event)[2],None)
        if not plans:prior=Thought(**decode_payload(payload))
        plans.append(dict(event_id=event.id,fingerprint=fingerprint,payload=payload))
    if revision is None:refuse('batch_semantic_no_unresolved')
    with closing(connect()) as db,db.cursor() as c:
        c.execute(f'SELECT {dbname}.commit_current_prospective_group(%s,%s,%s::jsonb,%s,%s::jsonb)',
                  (batch,token,_json(plans),*revision))
        status=c.fetchone()
    if status!=(True,):refuse('batch_publish_drift_scope_or_material')
    return 'committed'
