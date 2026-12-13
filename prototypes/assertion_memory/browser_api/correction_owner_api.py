"""Default-off browser control backed by an admitted server-side signer transport."""
import asyncio
from dataclasses import dataclass
import hmac
import re

from starlette.responses import JSONResponse
from .auth import COOKIE, check_origin
from .common import APIError
from prototypes.assertion_memory.correction_entitlement import CorrectionEntitlement
from prototypes.assertion_memory.graph_node_removal import check_request
from prototypes.assertion_memory.processing_control import Conflict, REVISION

CONTROL='graph-nodes/correct'
KEYS=('thought_id','thought_version','scope','correction_revision','revision')
HEADERS={'cache-control':'private, no-store'}


@dataclass(frozen=True)
class CorrectionOwnerBridge:
    """Inject only from the protected Visual mount, never from browser data."""
    stage: str
    entitlement: CorrectionEntitlement
    prepare: object
    commit: object

    def __post_init__(self):
        if (self.stage not in ('test','prod') or type(self.entitlement) is not CorrectionEntitlement
                or self.entitlement.lane!=self.stage or not callable(self.prepare) or not callable(self.commit)):
            raise ValueError('Invalid correction owner bridge')


def selection(fields, scope):
    try:
        check_request(fields['thought_id'],fields['thought_version'])
        if (fields['scope']!=scope or type(fields['correction_revision']) is not int
                or fields['correction_revision']<0 or type(fields['revision']) is not str
                or not REVISION.fullmatch(fields['revision'])):
            raise ValueError()
        return tuple(fields[k] for k in KEYS)
    except (TypeError,KeyError,ValueError):
        raise APIError('invalid_selection','Invalid or unavailable card selection',403) from None


async def control_correction(request, *, bridge, prepare, tickets):
    if type(bridge) is not CorrectionOwnerBridge:
        raise APIError('not_found','Unknown API resource',404)
    csrf=request.app.state.owner.session(request)
    if csrf is None:
        raise APIError('owner_required','Owner session required',401)
    check_origin(request,required=True)
    if request.headers.getlist('origin')!=[request.app.state.public_origin]:
        raise APIError('origin_denied','Same-origin request required',403)
    tokens=request.headers.getlist('x-csrf-token')
    if len(tokens)!=1 or not hmac.compare_digest(csrf.encode(),tokens[0].encode()):
        raise APIError('csrf_denied','Owner session CSRF required',403)
    if request.headers.getlist('content-type')!=['application/json']:
        raise APIError('invalid_request','Expected JSON',415)
    from .app import body
    from .browser_owner_api import ticket_hash
    owner=ticket_hash(request.cookies.get(COOKIE,''))
    payload=await body(request,limit=128_000,unique=True)
    if type(payload) is not dict:
        raise APIError('invalid_request','Expected JSON object',400)
    prefix=(owner,bridge.stage,CONTROL)
    try:
        if prepare:
            if set(payload)!={'thought_id'}:
                raise APIError('invalid_request','Expected thought ID only',400)
            try:
                check_request(payload['thought_id'],1)
            except ValueError:
                raise APIError('invalid_request','Invalid thought ID',400) from None
            state=await asyncio.to_thread(bridge.prepare,{'stage':bridge.stage,'thought_id':payload['thought_id'],
                                                          'expected_revision':'0'*32})
            if type(state) is not dict or state.get('stage')!=bridge.stage or state.get('thought_id')!=payload['thought_id']:
                raise APIError('invalid_selection','Invalid or unavailable card selection',403)
            key=selection(state,bridge.entitlement.canonical_scope)
            return JSONResponse(dict(zip(KEYS,key),prepare_ticket=tickets.issue((*prefix,*key))),headers=HEADERS)
        if (set(payload)!=set(KEYS)|{'prepare_ticket','request_id','changes'}
                or type(payload['prepare_ticket']) is not str or type(payload['request_id']) is not str
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,255}',payload['request_id'])
                or type(payload['changes']) is not dict or not payload['changes']
                or set(payload['changes'])-{'text','event_time'}):
            raise APIError('invalid_request','Invalid correction command',400)
        key=selection(payload,bridge.entitlement.canonical_scope)
        tickets.consume(payload['prepare_ticket'],(*prefix,*key))
        card,version,scope,correction,revision=key
        result=await asyncio.to_thread(bridge.commit,dict(stage=bridge.stage,thought_id=card,
            scope=scope,thought_version=version,expected_correction_revision=correction,
            expected_revision=revision,request_id=payload['request_id'],changes=payload['changes']))
        if (type(result) is not dict or result.get('stage')!=bridge.stage or result.get('thought_id')!=card
                or result.get('thought_version')!=version or result.get('correction_revision')!=correction+1):
            raise APIError('owner_api_unavailable','Correction receipt unavailable',503)
        return JSONResponse({k:result[k] for k in ('thought_id','thought_version','correction_revision')},headers=HEADERS)
    except Conflict:
        return JSONResponse({'error':'correction_changed',
            'message':'Карточка изменилась. Откройте её заново перед исправлением.'},
            status_code=409,headers=HEADERS)
