import hashlib
import os
from pathlib import Path
import tempfile
import unittest

from stage_existing_test_launcher import DIRECTORY, NAMES, SLOT, _stage


class ExistingTestStaging(unittest.TestCase):
    def test_fixed_inert_bytes_and_drift_refusal(self):
        files = dict(zip(NAMES, (b'raise RuntimeError("not executed")\n',
                                 b'{}\n', b'[Service]\nExecStart=/bin/false\n')))
        pins = {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent = root / 'config'
            parent.mkdir()
            sentinels = {root / name: name.encode() for name in ('test-db', 'prod-db', 'venv')}
            for path, raw in sentinels.items():
                path.write_bytes(raw)
            (root / 'current').symlink_to('venv')
            before = {p: (p.stat().st_ino, p.read_bytes()) for p in sentinels}
            fd = os.open(parent, DIRECTORY)
            try:
                with self.assertRaises(ValueError):
                    _stage(fd, files | {NAMES[1]: b'changed'}, pins)
                self.assertEqual(list(parent.iterdir()), [])
                (parent / SLOT).symlink_to(root)
                with self.assertRaises(FileExistsError):
                    _stage(fd, files, pins)
                (parent / SLOT).unlink()
                _stage(fd, files, pins)
                target = parent / SLOT
                self.assertEqual({p.name:p.read_bytes() for p in target.iterdir()}, files)
                self.assertEqual(target.stat().st_mode & 0o777, 0o700)
                self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in target.iterdir()))
                with self.assertRaises(FileExistsError):
                    _stage(fd, files, pins)
            finally:
                os.close(fd)
            self.assertEqual((root / 'current').readlink(), Path('venv'))
            self.assertEqual({p: (p.stat().st_ino, p.read_bytes()) for p in sentinels}, before)
