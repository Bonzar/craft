"""Optional ordinary-capture adapter; no provider, flags, or live wiring here."""
from copy import deepcopy
from .frozen_source_envelope import FrozenObjection, FrozenSourceEnvelope
from .model import ModelError
from .thought_engine import SourceDraftRepairPending
from .thought_engine_contract import thought_drafts
from .thought_support import prepare_support

# Adapter consumes only objections already classified by a trusted verifier.
REASONS=frozenset({'unsupported_claim','missing_meaning','scope_mismatch'})


class FrozenSingleSource:
    def __init__(self, engine, admitted_cycle):
        self.engine=engine
        self.admitted_cycle=admitted_cycle

    def extract(self,event,context,*,arm_dispatch):
        _, identity, _, records, bases=self.engine._source_packet(event,context)
        catalog=prepare_support(records,bases)
        envelope=FrozenSourceEnvelope.bind(event.scope,[(identity,catalog.wire)])
        count=len(catalog.fragments)
        def parse(body):
            if type(body) is not dict or set(body)!={'thoughts','needs_detail'} or body['needs_detail'] is not None:
                raise ModelError('invalid frozen source draft envelope')
            rows=thought_drafts(body,support_count=count)
            if not rows:
                raise ModelError('empty frozen source draft requires coverage review')
            return rows
        # Construct exactly once; the admitted cycle controls isolation and
        # independently verifies frozen data. Repair API has no evidence input.
        arm_dispatch(envelope.digest)
        with self.admitted_cycle() as cycle:
            initial=parse(cycle.construct(envelope))
            current=dict(enumerate(initial))
            attempts=dict.fromkeys(current,0)
            accepted={}
            while current:
                offered=tuple((slot, deepcopy(draft)) for slot,draft in current.items())
                objections=tuple(cycle.verify(envelope,offered))
                rejected={}
                for ref in objections:
                    if (type(ref) is not FrozenObjection or type(ref.slot) is not int or ref.slot not in current
                            or type(ref.option) is not int or not 0<=ref.option<count or ref.reason not in REASONS
                            or ref.slot in rejected):
                        raise ModelError('unbound frozen source objection')
                    rejected[ref.slot]=ref
                accepted.update((slot,draft) for slot,draft in current.items() if slot not in rejected)
                verified=lambda: self.engine._bind_constructed_drafts(
                    [accepted[slot] for slot in sorted(accepted)],catalog)[0]
                if not rejected:
                    return verified()
                if any(attempts[slot]>=3 for slot in rejected):
                    raise SourceDraftRepairPending('frozen source repair exhausted',verified(),
                        [{'role':'frozen_residual','slot':ref.slot,'option':ref.option,'reason':ref.reason,
                          'snapshot_sha256':envelope.digest} for ref in rejected.values()])
                for slot in rejected:
                    attempts[slot]+=1
                supplied=cycle.repair(envelope.digest,tuple(rejected.values()))
                if type(supplied) is not dict or set(supplied)!=set(rejected):
                    raise ModelError('frozen repair must revise exactly the rejected slots')
                current={}
                for slot, body in supplied.items():
                    repaired=parse(body)
                    if len(repaired)!=1:
                        raise ModelError('frozen repair must return one draft per slot')
                    current[slot]=repaired[0]
        return []

    def resume(self,event,context,accepted,feedback):
        # Never silently create a replacement cycle after a sealed, exhausted
        # invocation or adopt an unrelated existing/legacy checkpoint.
        raise ModelError('frozen source checkpoint requires explicit recovery')
