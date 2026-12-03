"""Fictional releases exercise actual Core and Retention path/locking contracts."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import release_core as core
from release_retention import Retention, Store, TEST_ROLLBACK
from test_release_post_commit import archive, digest


class BaseTestRetention(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.store=self.root/'releases'
        self.store.mkdir()
        self.scope=Store('base',self.qualify)
        self.proof_log=[]
        self.hooks=[]
        self.deny=set()
        self.fail_smoke=set()
        self.replaced_prior=None

    @staticmethod
    def name(content):
        return 'a'*40+'-'+sha256(content).hexdigest()

    def qualify(self,path):
        if not core.is_prepared(path) or self.name((path/'fictional').read_bytes())!=path.name:
            raise ValueError('not a prepared artifact')

    def proof(self,_kind,active,inactive,_meta):
        self.assertEqual((self.root/'current').resolve(),active)
        self.assertFalse((self.root/core.PENDING).exists())
        self.assertEqual(self.hooks[-1],('smoke',active.name))
        self.proof_log.append(inactive.name)
        return inactive.name not in self.deny

    def hook(self,action,target):
        self.hooks.append((action,target.name))
        if action=='smoke' and target.name in self.fail_smoke:
            raise ValueError('fictional legacy smoke failure')
        if action=='restart' and self.replaced_prior:
            old=self.store/self.replaced_prior
            old.rename(self.root/'relocated')
            import shutil
            shutil.copytree(self.root/'relocated',old)

    def deploy(self,content,enabled=True):
        payload=archive(content)
        spec=core.ArchiveSpec('r|',100_000,100_000,1,lambda item,name:item.isfile() and name.as_posix()=='fictional',False)
        def factory(fd):
            return Retention(self.root,(self.scope,),lock_fd=fd,proof=self.proof,minimum=0,keep_local_previous=True)
        return core.deploy(BytesIO(payload),digest(payload),root=self.root,spec=spec,
            validate=lambda p:self.name((p/'fictional').read_bytes()),hook=self.hook,
            retention_factory=factory if enabled else None)

    def local(self):
        return {x.name for x in self.store.iterdir()}

    def test_no_sweep_until_healthy_commit_then_keep_current_and_previous(self):
        oldest=self.deploy(b'oldest',enabled=False)
        old=self.deploy(b'old',enabled=False)
        new=self.deploy(b'new')
        self.assertEqual({new,old},self.local())
        self.assertEqual([oldest],self.proof_log)
        self.assertEqual((self.root/TEST_ROLLBACK).read_text(),f'{new}\n{old}\n')
        latest=self.deploy(b'latest')
        self.assertEqual({latest,new},self.local())
        self.assertEqual([oldest,old],self.proof_log)

    def test_bad_smoke_keeps_previous_marker_and_old_builds(self):
        older=self.deploy(b'older')
        old=self.deploy(b'old')
        backup=(self.root/TEST_ROLLBACK).read_bytes()
        failing=self.name(b'failing')
        self.fail_smoke.add(failing)
        with self.assertRaisesRegex(ValueError,'smoke failure'):
            self.deploy(b'failing')
        self.assertEqual({older,old,failing},self.local())
        self.assertEqual(self.proof_log,[])
        self.assertEqual((self.root/TEST_ROLLBACK).read_bytes(),backup)
        self.assertEqual((self.root/'current').resolve(),self.store/old)

    def test_prior_without_live_smoke_defers_all_removals(self):
        older=self.deploy(b'older',enabled=False)
        old=self.deploy(b'old',enabled=False)
        self.fail_smoke.add(old)
        new=self.deploy(b'new')
        self.assertEqual({older,old,new},self.local())
        self.assertEqual(self.proof_log,[])
        self.assertFalse((self.root/TEST_ROLLBACK).exists())

    def test_independent_denial_wins_even_when_rollbacks_verified(self):
        busy=self.deploy(b'busy',enabled=False)
        old=self.deploy(b'old',enabled=False)
        self.deny.add(busy)
        new=self.deploy(b'new')
        self.assertEqual({busy,old,new},self.local())
        self.assertEqual(self.proof_log,[busy])

    def test_replaced_prior_defers_all_cleanup_without_faking_failed_activation(self):
        older=self.deploy(b'older',enabled=False)
        old=self.deploy(b'old',enabled=False)
        self.replaced_prior=old
        new=self.deploy(b'new')
        self.assertEqual({older,old,new},self.local())
        self.assertEqual(self.proof_log,[])
        self.assertFalse((self.root/TEST_ROLLBACK).exists())
        self.assertEqual((self.root/'current').resolve(),self.store/new)

    def test_repeating_same_build_does_not_rotate_rollback(self):
        old=self.deploy(b'old',enabled=False)
        new=self.deploy(b'new')
        self.deploy(b'new')
        self.assertEqual({old,new},self.local())
        self.assertEqual((self.root/TEST_ROLLBACK).read_text(),f'{new}\n{old}\n')

    def test_missing_prior_binding_refuses_cleanup_in_same_revision_redeploy(self):
        old=self.deploy(b'old',enabled=False)
        active=self.deploy(b'active',enabled=False)
        self.deploy(b'active')
        self.assertEqual({old,active},self.local())
        self.assertFalse(self.proof_log)


if __name__=='__main__':
    unittest.main()
