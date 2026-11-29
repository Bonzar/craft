import unittest
from render_dropins import render, PROJECTS

class ConfigProof(unittest.TestCase):
    def test_only_same_lane_path_and_retained_trace_args(self):
        pins={"test":"a"*20,"prod":"b"*20}
        for lane, other in (("test","prod"),("prod","test")):
            result=render("0"*64,pins)[f"assertion-monium-traces@{lane}.service"]
            self.assertIn(f"/credentials/{lane}/{pins[lane]}.cred",result)
            self.assertIn(f"traces-common.yaml --config=/etc/assertion-monium/traces-{lane}.yaml",result)
            self.assertIn(PROJECTS[lane],result)
            self.assertNotIn(pins[other],result)
            self.assertNotIn(PROJECTS[other],result)
            self.assertNotIn("EnvironmentFile=",result)
            self.assertIn(f"--config=%d/monium-logs-{lane}.yaml", result)
            self.assertNotIn("credential_exec.py",result)
            self.assertNotIn("MONIUM_LOGS_APPLICATION_KEY",result)

    def test_reject_unpaired_and_injected_pins(self):
        for p in ({"test":"a"*20},{"test":"a"*20,"prod":"a"*20},{"test":"../x","prod":"b"*20}):
            with self.assertRaises(ValueError): render("0"*64,p)
