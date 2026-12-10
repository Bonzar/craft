from pathlib import Path
import os
import runpy
import tempfile
import unittest

HERE=Path(__file__).resolve().parent
J=runpy.run_path(str(HERE/"test-gate-activation-journal.py"))["Journal"]
M=runpy.run_path(str(HERE/"test-gate-activation-state.py"))["Marker"]

class JournalTest(unittest.TestCase):
    def setUp(self):
        self.temp=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path=self.temp/"root"
        self.path.mkdir(mode=0o700)
        self.j=J(self.path,M,owner=os.getuid(),_fixture_parent=self.temp)
        self.m=M("old","new","socket","outside","intent","cold_bootstrap")

    def test_durable_record_round_trip_and_lock_exclusion(self):
        with self.assertRaises(ValueError): self.j.write_durable_marker(self.m)
        with self.j.test_activation_lock():
            self.assertIsNone(self.j.read_durable_marker())
            self.j.write_durable_marker(self.m)
            other=J(self.path,M,owner=os.getuid(),_fixture_parent=self.temp)
            with self.assertRaises(BlockingIOError):
                with other.test_activation_lock(): pass
        with other.test_activation_lock():
            self.assertEqual(other.read_durable_marker(),self.m)
            other.clear_durable_marker()
            self.assertIsNone(other.read_durable_marker())

    def test_marker_symlink_and_malformed_data_are_rejected(self):
        outside=self.temp/"outside"
        outside.write_text("do not read")
        self.j.marker_path.symlink_to(outside)
        with self.j.test_activation_lock(),self.assertRaises(OSError):
            self.j.read_durable_marker()
        self.j.marker_path.unlink()
        self.j.marker_path.write_text('{"old":"one","old":"two"}')
        self.j.marker_path.chmod(0o600)
        with self.j.test_activation_lock(),self.assertRaises(ValueError):
            self.j.read_durable_marker()
        self.assertEqual(outside.read_text(),"do not read")

    def test_nonprivate_state_directory_rejected(self):
        self.path.chmod(0o777)
        with self.assertRaises(ValueError):
            J(self.path,M,owner=os.getuid(),_fixture_parent=self.temp)

if __name__=="__main__": unittest.main()
