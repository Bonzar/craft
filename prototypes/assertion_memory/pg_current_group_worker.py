"""Current frozen whole-window path for authorized isolated TEST direct-source NEW."""
from contextlib import closing
from hashlib import sha256
import json
import re

from .capture import RawEvent
from .model import ModelError
from .frozen_single_source import FrozenSingleSource
from .native_assertion_check import (ClosedCatalog,_source_review_origin,
                                     project_assertion_check,effective_verdict,decode_verdict)
from .pg_current_new_worker import _ExactPosting
from .pg_current_attributed_worker import _ConfirmedPosting
from .pg_current_source_worker import _PlanningOnlyEngine
from .thought_publication import _one
from .thought_source_policy import event_eligibility
from .thought_store import _json


def run_group(connect,schema,batch,cycle,assertion_agents,*,native_scope=None):
    if not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',schema):
        raise ValueError('explicit protected batch scope required')
    dbname='"'+schema+'"'
    def call(statement, args):
        with closing(connect()) as db, db.cursor() as c:
            if not db.autocommit:
                raise ValueError('exact protected worker required')
            c.execute(statement,args)
            return c.fetchone()
    if native_scope is None:
        if not re.fullmatch('[a-f0-9]{64}',batch):
            raise ValueError('explicit protected batch scope required')
        claim=call(f'SELECT * FROM {dbname}.claim_current_group(%s,120)',(batch,))
    else:
        selected=call(f'SELECT * FROM {dbname}.claim_native_attributed_group(%s,%s,120)',native_scope)
        claim=None
        if selected is not None:
            batch,raw,token=selected
            claim=raw,token
    if claim is None:return 'not_claimed'
    raw,token=claim
    events=[RawEvent(**dict(e,metadata=json.loads(e['metadata']))) for e in raw]
    def refuse(reason):
        if native_scope is not None:
            if call(f'SELECT {dbname}.finish_native_attributed_group(%s,%s,NULL)',(batch,token))==(True,):
                return 'blocked'
            return 'not_claimed'
        if call(f'SELECT {dbname}.block_current_group(%s,%s,%s,%s)',
                (batch,token,[event.id for event in events],reason))!=(True,):
            raise ValueError('whole native group refusal lost its exact lease')
        raise ValueError(reason)

    try:
        plans = _checked_plans(events, raw, cycle, assertion_agents)
    except (ValueError, ModelError) as exc:
        return refuse(str(exc) if str(exc).startswith('batch_semantic_no_') else 'batch_semantic_no_unsupported')
    if native_scope is not None:
        status=call(f'SELECT {dbname}.finish_native_attributed_group(%s,%s,%s::jsonb)',(batch,token,_json(plans)))
    else:
        status=call(f'SELECT {dbname}.commit_current_group(%s,%s,%s::jsonb,120)',(batch,token,_json(plans)))
    if status!=(True,):return refuse('batch_publish_drift_scope_or_material')
    return 'committed'


def _checked_plans(events, raw, cycle, assertion_agents):
    if not all(event_eligibility(event)['allowed'] for event in events):
        raise ValueError('technical source exclusion does not enter bounded group')
    engine=_PlanningOnlyEngine(None)
    packet_pins=[]
    bound=FrozenSingleSource(engine,cycle).extract_sources(events,[],arm_dispatch=packet_pins.append)
    pin,=packet_pins
    plans=[]
    earlier_users = {}
    for event,raw_event in zip(events,raw):
        drafts=bound[event.id]
        assistant = event.metadata.get('role') == 'assistant'
        if not assistant:
            earlier_users[event.id] = (event,raw_event)
        if len(drafts)>1:
            raise ValueError('not exactly one NEW slot for this member')
        if not drafts:
            plans.append({'event_id':event.id})
            continue
        draft,bases=drafts[0]
        support = {}
        if assistant:
            supporting = {basis.get('event_id') for basis in bases} - {event.id}
            if len(supporting)!=1 or not supporting <= earlier_users.keys():
                raise ValueError('assistant draft needs exact earlier user corroboration')
            support = {key:earlier_users[key] for key in supporting}
            sink = _ConfirmedPosting(raw_event,next(iter(support.values()))[1])
        elif len(bases)==1 and bases[0].get('event_id')==event.id:
            sink = _ExactPosting(raw_event)
        else:
            raise ValueError('multi-origin link requires an independently attributed group contract')
        sources = {event.id: (event,raw_event), **support}
        spans = [(i,basis['event_id'],sources[basis['event_id']][0].prompt,
                  basis['span']['start'],basis['span']['end']) for i,basis in enumerate(bases)]
        catalog=ClosedCatalog([],spans,exact_read_snapshot=pin,source_origins={
            key:_source_review_origin(source.actor,source.source,source.metadata)
            for key,(source,_) in sources.items()})
        main,checker=assertion_agents
        proposal=main(catalog,draft)
        packet=project_assertion_check(catalog,proposal,draft)
        frozen=sha256(_json(packet).encode()).digest()
        answer=checker(json.loads(_json(packet)))
        current=sha256(_json(packet).encode()).digest()
        if proposal['action']!='new' or not effective_verdict(frozen,current,packet['mechanical'],answer):
            yes,reason,_=decode_verdict(answer)
            raise ValueError('batch_semantic_no_'+(reason if not yes else 'unresolved'))
        engine.thoughts=sink
        fingerprint,payload=_one(engine,draft,bases,engine._source_packet(event)[2],None)
        plans.append(dict(event_id=event.id,fingerprint=fingerprint,payload=payload))
    return plans
