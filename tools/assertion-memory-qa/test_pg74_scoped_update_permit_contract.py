from dataclasses import replace
from importlib import import_module
from hashlib import sha256
import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pg74_scoped_update_permit_contract import (
    Attempt, Completion, Correction, Head, Launch, Lease, Match, ProposedPermit, match_fixture,
)
from prototypes.assertion_memory.pg_isolated_runtime import IsolatedPGSettings


class PermitFixtureTest(unittest.TestCase):
    def setUp(self):
        self.launch=Launch('test','scoped_update','assertion-memory-v9.2.23',
                           'a'*64,'b'*64,'c'*64,'synthetic-session','synthetic-scope')
        self.receipt=Correction('d'*64,'event-'+'e'*64,'synthetic-stream','synthetic-epoch',3,'f'*64)
        self.head=Head('thought-'+'1'*32,1,'2'*64)
        self.lease=Lease(self.receipt.event_id,'3'*32,120)
        self.attempt=Attempt(self.launch,self.receipt,self.head,self.lease,'4'*64)
        self.permit=ProposedPermit(self.attempt,100,115)

    def decision(self, observed=None, now=110, **kwargs):
        return match_fixture(self.permit, observed or self.attempt, now=now, **kwargs)

    def test_exact_test_attempt_matches_as_a_fixture_only(self):
        self.assertEqual(self.decision(),Match.MATCHED_FIXTURE)
        self.assertEqual(self.permit.unsigned_bytes(),self.permit.unsigned_bytes())
        self.assertNotIn('signature',json.loads(self.permit.unsigned_bytes()))

    def test_existing_modes_and_prod_always_refuse(self):
        for stage,mode in [('test','legacy_pair'),('test','variable_held'),('prod','scoped_update')]:
            with self.subTest(stage=stage,mode=mode):
                old=replace(self.attempt,launch=replace(self.launch,stage=stage,mode=mode))
                self.assertEqual(match_fixture(ProposedPermit(old,100,115),old,now=110),Match.DENY_PROFILE)

    def test_wrong_session_scope_or_mount_refuses(self):
        for field,value in [('session','foreign'),('scope','foreign'),('mount_sha256','0'*64)]:
            with self.subTest(field=field):
                self.assertEqual(self.decision(replace(self.attempt,launch=replace(self.launch,**{field:value}))),
                                 Match.DENY_PROFILE)

    def test_wrong_receipt_refuses_even_if_event_id_matches(self):
        for field,value in [('receipt_sha256','0'*64),('delivery_seq',4),('epoch','other-epoch'),('batch_id','0'*64)]:
            with self.subTest(field=field):
                self.assertEqual(self.decision(replace(self.attempt,correction=replace(self.receipt,**{field:value}))),
                                 Match.DENY_RECEIPT)

    def test_old_or_expired_lease_requires_new_attempt(self):
        self.assertEqual(self.decision(replace(self.attempt,lease=replace(self.lease,token='9'*32))),
                         Match.REACQUIRE_LEASE)
        self.assertEqual(self.decision(now=120),Match.REACQUIRE_LEASE)

    def test_stale_head_requires_refreeze_and_newly_reviewed_attempt(self):
        current=replace(self.attempt,prior_head=replace(self.head,version=2,content_sha256='5'*64))
        self.assertEqual(self.decision(current),Match.REFREEZE_HEAD)
        next_permit=ProposedPermit(replace(current,reviewed_material_sha256='6'*64),110,115)
        self.assertEqual(match_fixture(next_permit,next_permit.attempt,now=111),Match.MATCHED_FIXTURE)

    def test_changed_identity_or_same_version_bytes_refuse(self):
        for head in (replace(self.head,thought_id='thought-'+'7'*32),replace(self.head,content_sha256='7'*64)):
            with self.subTest(head=head):
                self.assertEqual(self.decision(replace(self.attempt,prior_head=head)),Match.DENY_TARGET)

    def test_replay_is_read_only_and_conflicting_completion_refuses(self):
        after=replace(self.attempt,prior_head=replace(self.head,version=2))
        recorded=Completion(self.attempt,after.prior_head)
        self.assertEqual(self.decision(after,completed=recorded),Match.ALREADY_RECORDED)
        self.assertEqual(self.decision(after,completed=replace(recorded,attempt=replace(self.attempt,reviewed_material_sha256='8'*64))),
                         Match.DENY_COMPLETION_CONFLICT)

    def test_permit_time_or_material_is_independently_bound(self):
        self.assertEqual(self.decision(now=115),Match.DENY_PERMIT_TIME)
        self.assertEqual(self.decision(replace(self.attempt,reviewed_material_sha256='5'*64)),Match.DENY_MATERIAL)
        with self.assertRaisesRegex(ValueError,'lease bound'):
            ProposedPermit(self.attempt,100,121)

    def test_normal_runtime_has_no_scoped_update_mode(self):
        value=dict(stage='test',service={'provider':'none'},pg_isolated_scope=dict(
                   session=self.launch.session,scope=self.launch.scope,fingerprint='9'*64,mode='scoped_update'))
        with self.assertRaisesRegex(ValueError,'protected synthetic lane'):
            IsolatedPGSettings.from_verified(value,Path('/tmp'), 'https://visual.test',
                (8891,8893),(self.launch.release,self.launch.generation),'pg72_data_test',{},admitted=True)

    def test_normal_permit_parser_rejects_additive_attempt_fields(self):
        admission=import_module('prototypes.assertion_memory.pg_launch_admission')
        old_payload=dict(purpose='disconnected-postgresql-runtime',stage='test',release=self.launch.release,
               generation=self.launch.generation,config_sha256=sha256(b'fixture').hexdigest(),
               mount_sha256=self.launch.mount_sha256,issued_at=100,expires_at=115,
               scoped_update=json.loads(self.permit.unsigned_bytes()))
        with TemporaryDirectory() as root, patch.object(admission,'_protected',
                side_effect=(json.dumps(old_payload).encode(),b'test placeholder')), patch.object(admission,'run',
                return_value=CompletedProcess([],0)):
            with self.assertRaisesRegex(ValueError,'launch permit identity differs'):
                admission.verify_launch_admission(Path(root)/'base.json',b'fixture',
                                          (self.launch.release,self.launch.generation))
