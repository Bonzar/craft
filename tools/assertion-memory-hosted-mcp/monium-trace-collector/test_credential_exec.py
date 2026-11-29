import tempfile
from pathlib import Path
import unittest
from credential_exec import prepare


class EncryptedUnitBoundary(unittest.TestCase):
    def test_instance_separation_and_preserves_trace_args_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"CREDENTIALS_DIRECTORY": tmp, "MONIUM_TRACES_PROJECT": "existing"}
            p = Path(tmp)/"monium-logs-test"
            p.write_bytes(b"MONIUM_mock_test_only\n")
            argv, actual = prepare("test", ["--config=traces-common.yaml", "--config=traces-test.yaml"], env)
            self.assertEqual(argv[1:], ["--config=traces-common.yaml", "--config=traces-test.yaml"])
            self.assertEqual(actual["MONIUM_TRACES_PROJECT"], "existing")
            self.assertEqual(actual["MONIUM_LOGS_APPLICATION_KEY"], "MONIUM_mock_test_only")
            self.assertNotIn("MONIUM_LOGS_APPLICATION_KEY", env)
            with self.assertRaises(FileNotFoundError):
                prepare("prod", [], env)
            target = Path(tmp)/"monium-logs-prod"
            target.symlink_to(p)
            with self.assertRaises(OSError):
                prepare("prod", [], env)
