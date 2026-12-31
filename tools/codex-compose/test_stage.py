import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import stage


class StageTests(unittest.TestCase):
    def test_profile(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(stage, "protected"):
            root = Path(tmp)
            profile = root / "operator-profile"
            profile.symlink_to(root)
            with self.assertRaises(SystemExit):
                stage.operator_profile(root)
            profile.unlink()
            profile.mkdir()
            for mode, uid in [(0o40700, 0), (0o40750, 1002), (0o40700, 1002)]:
                with patch.object(Path, "lstat") as meta:
                    meta.return_value.st_uid = uid
                    meta.return_value.st_mode = mode
                    if uid == 1002 and mode == 0o40700:
                        self.assertEqual(stage.operator_profile(root), str(profile))
                    else:
                        with self.assertRaises(SystemExit):
                            stage.operator_profile(root)

    def test_path_is_idempotent_and_never_replaces_another_client(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(stage, "protected"):
            root = Path(tmp)
            link = root / "codex"
            self.assertTrue(stage.publish_client(root, link))
            self.assertFalse(stage.publish_client(root, link))
            link.unlink()
            link.write_text("existing")
            with self.assertRaises(SystemExit):
                stage.publish_client(root, link)
            self.assertEqual(link.read_text(), "existing")

    def test_failed_publication_rolls_back_new_link(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(stage, "protected"), \
                patch.object(stage, "stack"), \
                patch.object(stage, "verify", side_effect=[None, None, SystemExit()]):
            root = Path(tmp)
            link = root / "codex"
            with self.assertRaises(SystemExit):
                stage.activate(root, "b"*24, link)
            self.assertFalse(os.path.lexists(link))
            self.assertFalse(os.path.lexists(root / "current"))

    def test_login(self):
        version = subprocess.CompletedProcess([], 0, b"codex-cli 0.180.0", b"")
        for output in [b"Not logged in", b"Logged in using ChatGPT"]:
            login = subprocess.CompletedProcess([], 0, b"", output)
            with patch.object(stage.sp, "run", side_effect=[version, login]) as run:
                if output.startswith(b"Not"):
                    with self.assertRaises(SystemExit):
                        stage.verify(Path("/bin"))
                else:
                    stage.verify(Path("/bin"))
                self.assertEqual(run.call_args.args[0], ["/bin/codex", "login", "status"])
                self.assertEqual(run.call_args.kwargs["user"], 1002)

    def test_failed_login_before_or_after_switch(self):
        for responses in [[SystemExit()], [None, SystemExit()]]:
            with tempfile.TemporaryDirectory() as tmp, patch.object(stage, "stack") as stack, \
                    patch.object(stage, "verify", side_effect=responses):
                root = Path(tmp)
                old, new = "a"*24, "b"*24
                (root / "current").symlink_to(old + "/bin")
                with self.assertRaises(SystemExit):
                    stage.activate(root, new)
                self.assertEqual(os.readlink(root / "current"), old + "/bin")
                self.assertEqual(stack.call_args.args[1:3], (new, "down"))


if __name__ == "__main__":
    unittest.main()
