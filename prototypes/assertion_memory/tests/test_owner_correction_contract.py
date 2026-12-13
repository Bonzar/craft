"""Offline compatibility of proposed correction intent with existing proof primitives."""
import asyncio
import json
from pathlib import Path
import runpy
import sqlite3
import unittest

from prototypes.assertion_memory.graph_node_removal import PATH as ADMITTED_PATH
from prototypes.assertion_memory.queue_pause_proof import ProofRejected, make_owner_verifier, reserve_once


class OwnerCorrectionContract(unittest.TestCase):
    def test_exact_intent_and_lane_are_signed_without_admitting_correction_endpoint(self):
        now = 1_800_000_000
        owner = 'b' * 64
        secret = bytes(32)  # Synthetic fixture only.
        revision = 'c' * 32
        intent = dict(schema='owner-correction/v1', stage='test', scope='fixture-scope',
                      thought_id='card', expected_version=1, expected_correction_revision=0,
                      expected_revision=revision, request_id='request-1',
                      changes={'text': 'Correctly recorded'})
        wire = lambda data: json.dumps(data, separators=(',', ':')).encode()
        signer_module = Path(__file__).resolve().parents[3] / 'tools/assertion-memory-visual/asset-origin.py'
        signer = runpy.run_path(str(signer_module))['pause_signer']
        # Existing path only as a signature test domain. No HTTP handler is invoked.
        headers = signer('test', owner, secret, clock=lambda: now, route=ADMITTED_PATH)(wire(intent), revision)
        scope = {'method': 'PUT', 'path': ADMITTED_PATH,
                 'headers': [(k.lower().encode(), v.encode()) for k, v in headers.items()]}
        verify = make_owner_verifier(secret, owner, lane='test', path=ADMITTED_PATH, clock=lambda: now)
        proof = asyncio.run(verify(scope, wire(intent), revision))
        for field, value in [('stage', 'prod'), ('scope', 'other'), ('thought_id', 'other'),
                             ('expected_version', 2), ('expected_correction_revision', 1),
                             ('request_id', 'other'), ('changes', {'text': 'Altered'})]:
            with self.subTest(field=field), self.assertRaises(ProofRejected):
                asyncio.run(verify(scope, wire({**intent, field: value}), revision))
        for lane, instant in [('prod', now), ('test', now + 15)]:
            altered = make_owner_verifier(secret, owner, lane=lane, path=ADMITTED_PATH, clock=lambda: instant)
            with self.assertRaises(ProofRejected):
                asyncio.run(altered(scope, wire(intent), revision))
        correction_verify=make_owner_verifier(secret, owner, path='/api/v1/graph-nodes/correct')
        with self.assertRaises(ProofRejected):
            asyncio.run(correction_verify(scope, wire(intent), revision))
        with sqlite3.connect(':memory:') as db:
            db.execute('BEGIN IMMEDIATE')
            reserve_once(db, stage='test', expected_revision=revision, proof=proof,
                         path=ADMITTED_PATH, clock=lambda: now)
            with self.assertRaises(ProofRejected):
                reserve_once(db, stage='test', expected_revision=revision, proof=proof,
                             path=ADMITTED_PATH, clock=lambda: now)
