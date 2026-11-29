from contextlib import contextmanager
import hashlib
from pathlib import Path
import tempfile
import unittest

from publish_existing_test_launcher import CONFIG, MARKER, ROOT, UNIT, publish, static_unit
from render_base_image import render
from stage_existing_test_launcher import NAMES


class Publisher(unittest.TestCase):
    def test_lost_receipt_and_drift_refusal(self):
        spec = dict(uid=994, root=ROOT, dependencies=CONFIG,
                    wheels=CONFIG+'/wheels', wheel_lock=CONFIG+'/wheels.lock',
                    runtime_env=CONFIG+'/runtime.env', browser_port=8891)
        unit = static_unit(spec, service_uid=994).encode()
        self.assertIn(f'ConditionPathExists={MARKER}\n'.encode(), unit)
        self.assertNotIn(b'[Install]', unit)
        exact = dict(zip(NAMES, (b'# synthetic hook\n',
            render(spec)['portable-base-image.json'].encode(), unit)))
        pins = {name: hashlib.sha256(raw).hexdigest() for name, raw in exact.items()}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/UNIT
            class Operator:
                lock = (4, 15)
                path_lock = lock
                staged = exact.copy()
                loaded = False
                held = False
                writes = reloads = 0
                lost = True
                def test_service_uid(self): return 994
                @contextmanager
                def hold_canonical_test_lock(self):
                    self.held = True
                    try: yield self.lock
                    finally: self.held = False
                def attest_existing_test(self):
                    assert self.held
                    return self.path_lock
                def marker_absent(self): return True
                def read_exact_staged_files(self): return self.staged
                def read_fixed_unit(self): return path.read_bytes() if path.exists() else None
                def attest_manager_inactive(self, data):
                    if self.loaded: assert path.read_bytes() == data
                    return 'loaded' if self.loaded else 'not-found'
                def publish_fixed_static_unit(self, data):
                    assert self.held
                    with path.open('xb') as out: out.write(data)
                    self.writes += 1
                def reload_test_user_manager(self):
                    assert self.held
                    self.reloads += 1
                    self.loaded = True
                    if self.lost: raise InterruptedError('lost receipt after reload')
            op = Operator()
            def run(): publish(op, spec, approved_lock=(4, 15), reviewed_sha256=pins)
            for attr, bad in [('lock', (4, 16)), ('path_lock', (4, 16)),
                              ('staged', exact | {NAMES[0]: b'wrong'}),
                              ('staged', {NAMES[2]: unit})]:
                old = getattr(op, attr)
                setattr(op, attr, bad)
                with self.subTest(attr=attr), self.assertRaises(ValueError): run()
                self.assertFalse(path.exists())
                self.assertEqual((op.writes, op.reloads), (0, 0))
                setattr(op, attr, old)
            path.write_bytes(b'foreign dropped unit')
            with self.assertRaises(ValueError): run()
            self.assertEqual(path.read_bytes(), b'foreign dropped unit')
            path.unlink()
            with self.assertRaises(InterruptedError): run()
            op.lost = False
            inode = path.stat().st_ino
            run()
            self.assertEqual(path.stat().st_ino, inode)
            self.assertEqual(path.read_bytes(), unit)
            self.assertEqual((op.writes, op.reloads), (1, 1))
