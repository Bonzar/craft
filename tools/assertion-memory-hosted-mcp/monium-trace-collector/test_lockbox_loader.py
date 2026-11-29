import json, os, stat, subprocess, tempfile, unittest
from pathlib import Path
from lockbox_loader import ENTRY, SECRETS, PROFILES, stage

DOC = {"schema":"monium-logs-lockbox/v1","versions":{"test":"a"*20,"prod":"b"*20}}

class Loader(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "runtime"
        self.calls = []

    def fake(self, cmd, **kw):
        self.calls.append(cmd)
        lane = "test" if cmd[2] == PROFILES["test"] else "prod"
        assert kw["stderr"] is subprocess.DEVNULL or kw["stderr"] == subprocess.DEVNULL
        assert cmd[cmd.index("--id")+1] == SECRETS[lane]
        assert cmd[cmd.index("--version-id")+1] == DOC["versions"][lane]
        assert cmd[-1] == ENTRY
        return subprocess.CompletedProcess(cmd, 0, b"MONIUM_synthetic_" + lane.encode())

    def test_immutable_exact_per_lane_and_replay(self):
        stage(DOC, self.root, self.fake)
        stage(DOC, self.root, self.fake)
        self.assertEqual(len(self.calls),4)
        for lane in SECRETS:
            p = self.root/lane/(DOC["versions"][lane]+".env")
            self.assertEqual(stat.S_IMODE(p.stat().st_mode),0o600)
            self.assertEqual(p.read_text(),f"{ENTRY}=MONIUM_synthetic_{lane}\n")

    def test_second_lane_denied_does_not_stage_first(self):
        def bad(cmd,**kw):
            if cmd[2]==PROFILES["prod"]:
                return subprocess.CompletedProcess(cmd,1,b"could contain sensitive output")
            return self.fake(cmd,**kw)
        with self.assertRaises(ValueError):
            stage(DOC,self.root,bad)
        self.assertFalse(self.root.exists())

    def test_bad_value_and_shared_credential_are_denied(self):
        for key in (b"MONIUM_payload\nINJECT=1", b"MONIUM_same_synthetic"):
            with self.assertRaises(ValueError):
                stage(DOC,self.root,lambda cmd,**kw:subprocess.CompletedProcess(cmd,0,key))
            self.assertFalse(self.root.exists())

    def test_symlink_cannot_replace_runtime_dir(self):
        self.root.symlink_to(Path(self.temp.name),target_is_directory=True)
        with self.assertRaises(ValueError):
            stage(DOC,self.root,self.fake)
