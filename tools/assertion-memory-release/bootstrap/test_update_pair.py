from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from release_core import PENDING, current_target
from update_pair import Pair, update


class SimulatedSupervisor:
    def __init__(self):
        self.fail = None
        self.running = None
        self.checks = []

    def select(self, path, pair):
        self.stop()
        self.running = pair

    def smoke(self, path, pair):
        self.checks.append(pair)
        return self.running == pair and pair != self.fail

    def stop(self):
        self.running = None


class UpdatePair(TestCase):
    def test_old_pair_retained_and_restored_on_failed_new_smoke(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'releases').mkdir()
            (root/'deploy.lock').touch(mode=0o600)
            state = root/'state.sqlite3'
            state.write_bytes(b'fictional persistent bytes')
            supervisor = SimulatedSupervisor()
            def prepare(target, **inputs):
                target.mkdir()
            def run(pair, **kw):
                inputs = dict(base_revision=pair.base_revision, base_sha=pair.base_sha,
                              requirements_sha=pair.requirements_sha, runtime_sha=pair.runtime_sha,
                              visual_expected=dict(revision=pair.visual_revision,static_sha=pair.visual_sha))
                inputs.update(kw)
                return update(root,pair,inputs=inputs,supervisor=supervisor,prepare=prepare)
            before = Pair('a'*40,'b'*64,'c'*40,'d'*64,'e'*64,'f'*64)
            after = Pair('1'*40,'2'*64,'3'*40,'4'*64,'5'*64,'6'*64)
            old = run(before)
            supervisor.fail = after
            with self.assertRaisesRegex(RuntimeError,'paired HTTP smoke failed'):
                run(after)
            self.assertTrue(old.exists())
            self.assertEqual(current_target(root),str(old))
            self.assertEqual(supervisor.running,before)
            self.assertEqual(supervisor.checks,[before,after,before])
            self.assertEqual(state.read_bytes(),b'fictional persistent bytes')
            self.assertFalse((root/PENDING).exists())
            with self.assertRaisesRegex(ValueError,'protected pair identity'):
                unverified=Pair('6'*40,'7'*64,'8'*40,'9'*64,'0'*64,'b'*64)
                run(unverified,base_sha='c'*64)
