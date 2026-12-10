import hashlib
from pathlib import Path
import runpy
import unittest

HERE=Path(__file__).resolve().parent
A=runpy.run_path(str(HERE/"test-gate-cold-authority.py"))
Grant=runpy.run_path(str(HERE/"test-gate-activation-state.py"))["Grant"]

class Authority(unittest.TestCase):
    def setUp(self):
        self.pins=dict(old_revision="a"*40,source="b"*40,tag="craft-platform-manager-v1.10.2",
                       release_id=42,service_sha256="1"*64,socket_sha256="2"*64,gate_sha256="3"*64,
                       front="/var/lib/craft/runtime-test/base/codex/app-server.sock")
        self.record=dict(schema="craft.test-native-gate-operator-grant/v1",stage="test",mode="cold_bootstrap",
                         test_service=A["TEST_UNIT"],test_socket=A["TEST_SOCKET"],
                         candidate_source=self.pins["source"],candidate_tag=self.pins["tag"],candidate_release_id=42,
                         old_service_sha256="1"*64,old_socket_sha256="2"*64,old_gate_sha256="3"*64,
                         new_service_sha256="4"*64,new_gate_sha256="6"*64,outside_sha256="5"*64,
                         not_before_unix=100,expires_unix=400,allow_interrupt_test_only=True)

    def test_exact_operator_window_binds_old_and_new_identity(self):
        r=A["admission"](self.record,self.pins,wall_now=150,monotonic_now=15,grant_type=Grant)
        self.assertEqual(r,Grant("1"*64,"4"*64,"2"*64,"5"*64,220,"cold_bootstrap","3"*64,"6"*64))
        for wrong in (dict(stage="prod"),dict(mode="fenced_warm"),dict(expires_unix=401),
                      dict(not_before_unix=151),dict(expires_unix=190),dict(candidate_release_id=True),
                      dict(old_gate_sha256="0"*64),dict(allow_interrupt_test_only=1),
                      dict(test_socket="craft-codex-base-prod.socket"),dict(candidate_source="0"*40)):
            with self.subTest(wrong=wrong),self.assertRaises(ValueError):
                A["admission"](self.record|wrong,self.pins,wall_now=150,monotonic_now=15,grant_type=Grant)

    def test_unit_change_preserves_everything_except_one_pinned_script(self):
        oldpath=f"/opt/craft-codex-filter/test-revisions/{self.pins['old_revision']}/gateway.py"
        nextpath=f"/opt/craft-codex-filter/test-revisions/{self.pins['source']}/gateway.py"
        command=f"ExecStart=/opt/craft-codex-filter/venv/bin/python3 -I -B {oldpath} --socket-activation --listen {self.pins['front']} --workdir /var/lib/work --upstream /run/provider.sock\n"
        old=("[Service]\n"+command+"User=12001\n").encode()
        h=lambda b:hashlib.sha256(b).hexdigest()
        self.assertEqual(A["candidate_unit"](old,self.pins|dict(service_sha256=h(old))),old.replace(oldpath.encode(),nextpath.encode()))
        for invalid in (old+command.encode(),old.replace(b" -I ",b" "),old.replace(b"/run/provider.sock",b"/run/provider.sock;whoami")):
            with self.assertRaises(ValueError): A["candidate_unit"](invalid,self.pins|dict(service_sha256=h(invalid)))
        with self.assertRaises(ValueError): A["candidate_unit"](old,self.pins)

if __name__=="__main__": unittest.main()
