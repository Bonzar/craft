import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
D=runpy.run_path(str(HERE/"plan-test-gate-capsule.py"))
A=D["AUTH"]

class Plan(unittest.TestCase):
    def setUp(self):
        self.front="/var/lib/craft/runtime-test/base/codex/app-server.sock"
        self.source="1"*40
        self.s,self.t=D["SERVICE"],D["SOCKET"]
        self.filename=D["OLD_GATE"]
        self.exe=f"{D['INTERPRETER']} -I -B {self.filename} --socket-activation --listen {self.front} --workdir /var/lib/work --upstream /run/provider.sock"
        self.disk={D["UNIT_DIR"]/self.s:("ExecStart="+self.exe+"\n").encode(),
                   D["UNIT_DIR"]/self.t:f"ListenStream={self.front}\nService={self.s}\n".encode(),
                   self.filename:b"current gate"}
        self.fields={}
        for unit in (self.s,self.t):
            self.fields[unit]={"Id":unit,"LoadState":"loaded","FragmentPath":str(D["UNIT_DIR"]/unit),
                               "DropInPaths":"","NeedDaemonReload":"no","ActiveState":"active"}
        self.fields[self.s].update(ExecStart="{ path="+D["INTERPRETER"]+" ; argv[]="+self.exe+" ; ignore_errors=no ; }")
        self.fields[self.t].update(Listen=self.front+" (Stream)",Triggers=self.s)
        self.p=dict(source=self.source,tag="craft-platform-manager-v1.2.3",release_id=15,old_revision=None,
                    service_sha256=A["sha"](self.disk[D["UNIT_DIR"]/self.s]),
                    socket_sha256=A["sha"](self.disk[D["UNIT_DIR"]/self.t]),
                    gate_sha256=A["sha"](self.disk[self.filename]),front=self.front)

    def test_loaded_and_disk_guard_refuses_drift_and_pending(self):
        self.assertIsNone(D["check_installed"](self.p,read=self.disk.__getitem__,
                      loaded=self.fields.__getitem__,socket_witness=lambda _:None,marker=lambda _:False))
        for unit,key,value in ((self.s,"NeedDaemonReload","yes"),(self.s,"ExecStart","changed"),
                               (self.t,"Listen","wrong"),(self.t,"Triggers","prod"),
                               (self.s,"DropInPaths","unexpected"),(self.t,"ActiveState","inactive")):
            fields={k:dict(v) for k,v in self.fields.items()}
            fields[unit][key]=value
            with self.subTest(key=key),self.assertRaises(D["Guard"]):
                D["check_installed"](self.p,read=self.disk.__getitem__,loaded=fields.__getitem__,socket_witness=lambda _:None,marker=lambda _:False)
        with self.assertRaisesRegex(D["Guard"],"recovery-only"):
            D["check_installed"](self.p,read=self.disk.__getitem__,loaded=self.fields.__getitem__,marker=lambda _:True)
        with self.assertRaisesRegex(D["Guard"],"on-disk"):
            D["check_installed"](self.p,read=lambda k:self.disk[k]+b"drift",loaded=self.fields.__getitem__,socket_witness=lambda _:None,marker=lambda _:False)

    def test_validate_only_test_scope_and_protected_metadata(self):
        self.assertEqual(D["pins"](json.dumps(self.p).encode()),self.p)
        for change in ({"front":self.front.replace("runtime-test","runtime-prod")}, {"source":"main"},
                       {"old_revision":"../escape"}, {"source":"a"*39},{"release_id":True}):
            with self.assertRaises(D["Guard"]): D["pins"](json.dumps(self.p | change).encode())

    def test_verify_pinned_signer_and_hard_block_even_if_guards_green(self):
        scope=D["plan"].__globals__
        with patch.dict(scope,{"guarded_bytes":lambda *a,**k:json.dumps(self.p).encode(),
                             "verify_release":lambda *a:None,"check_installed":lambda *a:None,
                             "run":lambda *a: self.fail("must not invoke runtime/direct model") }):
            self.assertEqual(D["plan"]("/unused","/unused"),{
                 "activation":"blocked_no_authoritative_test_session_drain",
                 "candidate":"verified","installed":"unchanged"})
        rb=json.dumps(dict(repo="Bonzar/craft",product="manager",source_sha=self.source,
                    release_tag=self.p["tag"],draft_release_id=15,asset=A["ARCHIVE"],
                    gate_test_capsule={"transfer_sha256":A["sha"](b"fixture binary")})).encode()
        def file(path,**_):
            return rb if path.name==A["RECEIPT"] else b"fixture binary"
        calls=[]
        def invoke(command):
            calls.append(command)
            if "/git/ref/tags/" in command[-1]:
                return json.dumps(dict(ref="refs/tags/"+self.p["tag"],object=dict(type="commit",sha=self.source))).encode()
            return b"{}"
        with patch.dict(scope,{"guarded_bytes":file,"run":invoke}), patch.dict(A,{"local":lambda *a:True,"final_assets":lambda *a:None}):
            D["verify_release"](Path("/fixture"),self.p)
        self.assertEqual(len(calls),4)
        for call in calls[:2]:
            self.assertEqual(call[:3],["gh","attestation","verify"])
            self.assertEqual(call[call.index("--signer-digest")+1],self.source)
            self.assertEqual(call[call.index("--source-digest")+1],self.source)
            self.assertIn("--deny-self-hosted-runners",call)
        self.assertEqual(calls[-2],["gh","api","repos/Bonzar/craft/releases/tags/"+self.p["tag"]])
        self.assertEqual(calls[-1],["gh","api","repos/Bonzar/craft/git/ref/tags/"+self.p["tag"]])

    def test_launch_branch_exclusive_runs_before_any_ordinary_preflights(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            python=root/"python3"
            python.write_text("#!/bin/sh\nprintf '%s\\n' \"$*\" >\"$BRANCH_MARK\"\nexit 20\n")
            python.chmod(0o700)
            rawenv=dict(os.environ,PATH=f"{root}:{os.environ['PATH']}",BRANCH_MARK=str(root/"branch"),
                CRAFT_TEST_GATE_PIN_FILE="/fixture/pin",CRAFT_TEST_GATE_RELEASE_DIR="/fixture/assets")
            rawenv.pop("CRAFT_MANAGER_CONFIG_FILE",None)
            proc=subprocess.run(["bash",str(HERE/"start.sh"),"--plan-test-gate-capsule"],env=rawenv,capture_output=True)
            self.assertEqual(proc.returncode,20,proc.stderr)
            self.assertEqual((root/"branch").read_text().strip(),"-B manager/plan-test-gate-capsule.py /fixture/pin /fixture/assets")
            (root/"branch").unlink()
            proc=subprocess.run(["bash",str(HERE/"start.sh"),"--plan-test-gate-capsule","--test-lane"],env=rawenv,capture_output=True)
            self.assertEqual(proc.returncode,2)
            self.assertFalse((root/"branch").exists())

    def test_path_guard_rejects_symlink_and_relative_path_without_privileges(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp).resolve()/"file"
            p.write_bytes(b"data")
            s=p.with_name("link")
            s.symlink_to(p)
            for path in (s,Path("file")):
                with self.assertRaisesRegex(D["Guard"],"noncanonical"):
                    D["guarded_bytes"](path)

if __name__=="__main__": unittest.main()
