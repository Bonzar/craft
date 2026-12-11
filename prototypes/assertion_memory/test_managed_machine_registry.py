"""Offline first-start and restart proofs for managed lane-local device custody."""
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from .machine_device_registry import MachineDeviceError, MachineDeviceRegistry


class ManagedMachineRegistryTest(TestCase):
    def test_first_empty_then_same_registry_and_scope_on_restart(self):
        with TemporaryDirectory() as root:
            base=Path(root).resolve()
            registries={}
            for lane in ('test','prod'):
                state=base/lane
                state.mkdir(mode=0o700)
                r=MachineDeviceRegistry.open_managed(state,lane,reserved=('d'*64,))
                self.assertEqual(r.status()['items'],[])
                self.assertEqual(r.machine_digests(),())
                self.assertEqual(stat.S_IMODE(r.path.stat().st_mode),0o600)
                self.assertEqual(stat.S_IMODE(r.path.parent.stat().st_mode),0o700)
                self.assertEqual((r.path.stat().st_nlink,list(r.path.parent.iterdir())),(1,[r.path]))
                data=dict(stage=lane,expected_revision=r.status()['revision'],action='enroll',
                          fingerprint=('a' if lane=='test' else 'b')*64,label='Synthetic owner approval')
                proof=r.prepare('c'*64,data)['operation_proof']
                r.commit('c'*64,data,proof)
                keep=r.status()
                after=MachineDeviceRegistry.open_managed(state,lane,reserved=('d'*64,))
                self.assertEqual((r.identity,keep),(after.identity,after.status()))
                registries[lane]=after
            self.assertTrue(set(registries['test'].machine_digests()).isdisjoint(registries['prod'].machine_digests()))
            with self.assertRaisesRegex(MachineDeviceError,'device_registry_stage_untrusted'):
                MachineDeviceRegistry.open_managed(base/'test','prod',reserved=())
            self.assertEqual(registries['test'].machine_digests(),('a'*64,))

    def test_failures_never_create_or_replace_selected_path(self):
        with TemporaryDirectory() as root:
            base=Path(root).resolve()
            for defect in ('foreign','partial','symlink','loop','stale-sidecar','bad-directory','failed-builder'):
                with self.subTest(defect=defect):
                    state=base/defect
                    state.mkdir(mode=0o700)
                    authority=state/'machine-devices'
                    authority.mkdir(mode=0o700)
                    path=authority/'registry.sqlite3'
                    if defect=='foreign':
                        MachineDeviceRegistry.initialize(path,'prod')
                    if defect=='partial':
                        MachineDeviceRegistry.initialize(path,'test')
                        with sqlite3.connect(path) as db:
                            db.execute('DROP TABLE proofs')
                    if defect=='symlink':
                        path.symlink_to(base/'absent')
                    if defect=='loop':
                        path.symlink_to(path.name)
                    if defect=='stale-sidecar':
                        path.with_name(path.name+'-wal').write_bytes(b'not a main DB')
                    if defect=='bad-directory':
                        authority.chmod(0o750)
                    before={p.name:p.read_bytes() if p.is_file() and not p.is_symlink() else None
                            for p in authority.iterdir()}
                    mode=authority.stat().st_mode
                    if defect=='failed-builder':
                        with patch.object(MachineDeviceRegistry,'initialize',side_effect=OSError('synthetic disk error')):
                            with self.assertRaises(OSError):
                                MachineDeviceRegistry.open_managed(state,'test',reserved=())
                    else:
                        with self.assertRaises((ValueError,sqlite3.Error)):
                            MachineDeviceRegistry.open_managed(state,'test',reserved=())
                    self.assertEqual(mode,authority.stat().st_mode)
                    self.assertEqual(before,{p.name:p.read_bytes() if p.is_file() and not p.is_symlink() else None
                                             for p in authority.iterdir()})
