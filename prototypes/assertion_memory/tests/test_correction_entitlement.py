from dataclasses import replace
import unittest

from prototypes.assertion_memory.correction_entitlement import parse_correction_entitlement, require_correction_scope
from prototypes.assertion_memory.queue_pause_proof import ProofRejected, ProvenOwner


class CorrectionEntitlement(unittest.TestCase):
    def test_separate_lane_entitlements_explicitly_allow_only_own_scope(self):
        for lane in ('test', 'prod'):
            with self.subTest(lane=lane):
                proof = ProvenOwner('a'*64, 'b'*32, 1, 16, 'c'*32, lane)
                policy = dict(owner_sha256=proof.owner, lane=lane, canonical_scope='scope:fixture-A')
                args = dict(proof=proof, bound_lane=lane, requested_scope='scope:fixture-A',
                            target_scope='scope:fixture-A')
                parse = lambda x: parse_correction_entitlement(x, bound_lane=lane, bound_owner=proof.owner)
                self.assertIsNone(parse({}))
                admitted = parse({'owner_correction_entitlement': policy})
                self.assertEqual(require_correction_scope(admitted, **args), 'scope:fixture-A')
                for disabled in (None, {}, {**policy, 'canonical_scope': '*'},
                                 {**policy, 'canonical_scope': ''}, {**policy, 'extra': True},
                                 {**policy, 'lane': 'prod' if lane == 'test' else 'test'}):
                    with self.subTest(policy=disabled), self.assertRaises(ProofRejected):
                        parse({'owner_correction_entitlement': disabled})
                with self.assertRaises(ProofRejected):
                    require_correction_scope(None, **args)
                for change in (dict(proof=replace(proof,owner='d'*64)), dict(proof=None),
                               dict(requested_scope='scope:fixture-B'),
                               dict(requested_scope='scope:fixture-a'),
                               dict(target_scope='scope:fixture-B'), dict(target_scope=None)):
                    with self.subTest(change=change), self.assertRaises(ProofRejected):
                        require_correction_scope(admitted, **{**args, **change})
