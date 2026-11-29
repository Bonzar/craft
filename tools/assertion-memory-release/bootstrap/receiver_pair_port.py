"""Controller-side port for a scoped paired operation; no network or shell."""
from dataclasses import dataclass
import re

from bind_pair import Binding
from update_pair import update
from provision_consumer import activate_new_vm

ID=re.compile('[1-9][0-9]{0,19}')
SHA=re.compile('[a-f0-9]{64}')


@dataclass(frozen=True)
class Request:
    lane: str
    run: str
    attempt: str
    base_artifact: str
    visual_artifact: str
    base_zip: str
    visual_zip: str
    pair: str

    def __post_init__(self):
        if (self.lane not in ('test','prod') or self.attempt!='1'
                or not all(type(s) is str and ID.fullmatch(s)
                           for s in (self.run,self.base_artifact,self.visual_artifact))
                or self.base_artifact==self.visual_artifact
                or not all(type(s) is str and SHA.fullmatch(s) for s in (self.base_zip,self.visual_zip))
                or type(self.pair) is not str or not re.fullmatch('[a-f0-9]{40}-[a-f0-9]{64}',self.pair)):
            raise ValueError('malformed paired operation identity')


@dataclass(frozen=True)
class Terminal:
    request: Request
    installed: str


@dataclass(frozen=True)
class FreshHost:
    """Supplied only by the trusted fixed controller, never wire input."""
    spec: dict
    bundle: object
    config_owner_uid: int


def activate_pair(binding, request, *, controller, supervisor, fresh=None):
    """Call only after controller provides independent protected authority.

    controller.verify_base/verify_visual independently qualify the existing
    product and lane authorizations against the exact request. Their success
    is necessary but does not by itself authorize the new combined operation.
    The separate fixed controller approve_pair verifies that combined
    operation; reserve_once is the existing durable/independent nonce boundary.
    """
    if type(binding) is not Binding or type(request) is not Request:
        raise ValueError('expected protected bound release identities')
    expected=Request(request.lane,request.run,request.attempt,binding.base_artifact,
                     binding.visual_artifact,binding.base_zip_sha,binding.visual_zip_sha,binding.pair.name)
    if request!=expected or binding.inputs.get('lane')!=request.lane:
        raise ValueError('requested pair differs from admitted artifacts or lane')
    if controller.verify_base(request,binding) is not True or controller.verify_visual(request,binding) is not True:
        raise ValueError('missing existing exact lane authorization')
    if controller.approve_pair(request) is not True:
        raise ValueError('combined operation not independently authorized')
    if request.lane=='prod':
        test=Request('test',request.run,request.attempt,request.base_artifact,
                     request.visual_artifact,request.base_zip,request.visual_zip,request.pair)
        if controller.verified_test(request)!=Terminal(test,request.pair):
            raise ValueError('PROD requires same-run same-artifact terminal TEST')
    root=controller.scope_root(request.lane)
    if root is None or (fresh is not None and
                        (type(fresh) is not FreshHost or str(root)!=fresh.spec.get('pair_root'))):
        raise ValueError('fresh scope differs from protected receiver root')
    if controller.reserve_once(request) is not True:
        raise ValueError('paired transaction is not durably reserved')
    if fresh is None:
        target=update(root,binding.pair,inputs=binding.inputs,supervisor=supervisor)
    else:
        target=activate_new_vm(fresh.spec,binding.pair,inputs=binding.inputs,supervisor=supervisor,
                               bundle=fresh.bundle,config_owner_uid=fresh.config_owner_uid)
    if target.name!=request.pair:
        raise ValueError('wrong terminal portable release')
    # The caller's checked writer must durably publish this; response alone
    # is not TEST authority. Lost ACK requires trusted native reconciliation.
    return Terminal(request,target.name)
