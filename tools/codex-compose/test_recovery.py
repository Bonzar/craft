"""Real filesystem and process crash. Only Compose and login are substituted."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import stage

A, B = 'a'*24, 'b'*24


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for version in A, B:
            (self.root/version/'bin').mkdir(parents=True)
        self.current = self.root/'current'
        self.current.symlink_to(A+'/bin')
        self.flag(A).touch()
        self.starts = []
        self.down_error = self.crash = self.reject_b = False
        for name in ('stack', 'verify'):
            mock = patch.object(stage, name, getattr(self, name))
            mock.start()
            self.addCleanup(mock.stop)

    def flag(self, version):
        return self.root/version/'running'

    def stack(self, root, version, op, *args):
        if op == 'up':
            self.starts.append(version)
            self.flag(version).touch()
        else:
            self.assertEqual(op, 'down')
            self.assertNotEqual(os.readlink(self.current), version+'/bin')
            if self.down_error:
                raise OSError('down failed')
            self.flag(version).unlink(missing_ok=True)

    def verify(self, path):
        if self.crash and path == self.current:
            os._exit(47)
        if self.reject_b and path.resolve() == self.root/B/'bin':
            raise RuntimeError('unhealthy B')

    def interrupted(self):
        pid = os.fork()
        if not pid:
            self.crash = True
            try:
                stage.activate(self.root, B)
            finally:
                os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 47)
        self.assertTrue((self.root/'.pending').exists())

    def check_retries(self, target):
        for _ in range(2):
            stage.activate(self.root, target)
            self.assertEqual(os.readlink(self.current), target+'/bin')
            self.assertEqual([v for v in (A, B) if self.flag(v).exists()], [target])
            self.assertFalse((self.root/'.pending').exists())

    def test_crash(self):
        self.interrupted()
        self.check_retries(B)

    def test_failed_down(self):
        self.down_error = True
        with self.assertRaises(OSError):
            stage.activate(self.root, B)
        self.down_error = False
        self.check_retries(B)

    def test_crash_unhealthy_new_explicit_rollback(self):
        self.interrupted()
        self.reject_b = True
        with self.assertRaises(RuntimeError):
            stage.activate(self.root, B)
        self.assertTrue(self.flag(A).exists())
        stage.activate(self.root, A)
        self.assertEqual(self.starts, [A])
        self.check_retries(A)

    def test_bad_journal(self):
        (self.root/'.pending').write_text('invalid')
        with self.assertRaises(SystemExit):
            stage.activate(self.root, B)
        self.assertFalse(self.flag(B).exists())
        self.assertTrue(self.flag(A).exists())


if __name__ == '__main__':
    unittest.main()
