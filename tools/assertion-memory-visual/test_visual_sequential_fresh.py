from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import runtime_joint as joint


class SequentialFreshTest(unittest.TestCase):
    def test_failed_and_interrupted_first_start_restore_empty_then_exact_retry_does_not_restart(self):
        with TemporaryDirectory() as tmp:
            visual, runtime = (Path(tmp).resolve()/name for name in ('visual','runtime'))
            runtime.mkdir()
            candidate = {'static':'releases/'+'a'*64,'runtime':'versions/'+'b'*64}
            (visual/candidate['static']).mkdir(parents=True)
            (runtime/candidate['runtime']).mkdir(parents=True)
            (runtime/candidate['runtime']/'asset-origin.py').touch()
            (visual/'deploy.lock').touch(mode=0o600)
            changes = []
            def activate(smoke):
                return joint.run(visual,runtime,candidate,validate=lambda p:p.name,
                                 restart=lambda:changes.append('start'),
                                 stop_and_verify=lambda:changes.append('stop') or True,
                                 smoke=smoke)
            def fail(_):
                raise ValueError('bad readiness')
            with self.assertRaisesRegex(RuntimeError,'empty state restored'):
                activate(fail)
            self.assertEqual(changes,['start','stop'])
            self.assertFalse(any((root/'current').is_symlink() for root in (visual,runtime)))
            def power_loss(_):
                raise KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                activate(power_loss)
            self.assertTrue((runtime/joint.JOURNAL).exists())
            with self.assertRaisesRegex(RuntimeError,'recovered empty'):
                activate(lambda _: None)
            self.assertFalse((runtime/joint.JOURNAL).exists())
            self.assertFalse(any((root/'current').is_symlink() for root in (visual,runtime)))
            self.assertEqual(activate(lambda _: None),candidate)
            self.assertEqual(activate(lambda _: None),candidate)
            self.assertEqual(changes,['start','stop','start','stop','start'])
