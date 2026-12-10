import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
from types import SimpleNamespace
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

    def _protected_handoff_fixture(self):
        temp=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        fixture=runpy.run_path(str(HERE.parents[2]/"test-manager-test-gate-capsule.py"))
        case=fixture["CapsuleAuthority"]()
        case.setUp()
        case.make()
        self.addCleanup(case.doCleanups)
        root=case.manager.parent.resolve()
        src,tag,draft=fixture["SOURCE"],fixture["TAG"],23
        self.p.update(source=src,tag=tag,release_id=draft)
        receipt=case.receipt(case.cap)
        rb=json.dumps(receipt,sort_keys=True,separators=(",",":")).encode()
        rel=case.release(case.assets(receipt,False),False)
        cb=case.cap.read_bytes()
        sizes={A["ARCHIVE"]:case.manager.stat().st_size,A["ASSET"]:len(cb),A["RECEIPT"]:len(rb)}
        rel["assets"]=[dict(a,size=sizes[a["name"]],digest=("sha256:"+A["sha"](rb) if a["name"]==A["RECEIPT"] else a["digest"])) for a in rel["assets"]]
        fields=dict(schema="craft.manager-verified-release-handoff/v1",repo="Bonzar/craft",stage="test",
                    source_sha=src,release_tag=tag,release_id=draft,
                    signer=dict(workflow="Bonzar/craft/.github/workflows/release-craft-service.yml",
                                signer_digest=src,source_digest=src,source_ref="refs/heads/main",runner="github-hosted"),
                    immutable_release=rel,tag_target=dict(ref="refs/tags/"+tag,type="commit",sha=src),
                    capsule_manifest_sha256=receipt["gate_test_capsule"]["manifest_sha256"],
                    publisher=dict(run_id=1,job_id=2,run_attempt=1,source_sha=src,check="Check live signed TEST capsule preverification on the release controller"))
        path=temp/"trusted-handoff"
        data={root/A["RECEIPT"]:rb,root/A["ASSET"]:cb,path:json.dumps(fields).encode()}
        return fields,path,root,data

    def test_preverified_protected_handoff_never_calls_gh_and_freezes_canonical_bytes(self):
        fields,path,root,data=self._protected_handoff_fixture()
        def read(p,**kw): return data[p]
        def digest(p,size):
            self.assertEqual(p,root/A["ARCHIVE"])
            self.assertEqual(size,p.stat().st_size)
            return A["sha"](p.read_bytes())
        scope=D["verify_release"].__globals__
        with patch.dict(scope,{"guarded_bytes":read,"_digest_archive":digest,
                               "run":lambda *a:self.fail("resolved preverified handoff must never call gh")}):
            a=D["verify_release"](root,self.p,handoff=(path,A["sha"](data[path])))
            self.assertEqual(a,(data[root/A["RECEIPT"]],data[root/A["ASSET"]]))
            for changed in (dict(stage="prod"),dict(signer=fields["signer"]|{"runner":"self-hosted"}),
                            dict(tag_target=fields["tag_target"]|{"sha":"a"*40}),
                            dict(immutable_release=fields["immutable_release"]|{"immutable":False}),
                            dict(capsule_manifest_sha256="0"*64),dict(publisher=fields["publisher"]|{"run_attempt":2}),dict(verified=True)):
                rb=json.dumps(fields|changed).encode();data[path]=rb
                with self.subTest(changed=changed),self.assertRaises(ValueError):
                    D["verify_release"](root,self.p,handoff=(path,A["sha"](rb)))
            data[path]=json.dumps(fields).encode()
            with self.assertRaises(ValueError):D["verify_release"](root,self.p,handoff=(path,"0"*64))
            with self.assertRaises(ValueError):D["verify_release"](root,self.p,handoff=(root/"self",A["sha"](data[path])))
            for file in (A["RECEIPT"],A["ASSET"]):
                old=data[root/file]
                data[root/file]=old+b"x"
                with self.assertRaises(ValueError):D["verify_release"](root,self.p,handoff=(path,A["sha"](data[path])))
                data[root/file]=old
            with patch.dict(scope,{"_digest_archive":lambda *a:"0"*64}):
                with self.assertRaises(ValueError):D["verify_release"](root,self.p,handoff=(path,A["sha"](data[path])))

    def test_handoff_mode_refuses_receipt_capsule_or_proof_changed_during_rehash(self):
        _,path,root,data=self._protected_handoff_fixture()
        scope=D["verify_release"].__globals__
        for target in (path,root/A["RECEIPT"],root/A["ASSET"]):
            pristine=dict(data)
            def digest(p,size):
                pristine[target]+=b" "
                return A["sha"](p.read_bytes())
            with self.subTest(target=target.name),patch.dict(scope,{
                "guarded_bytes":lambda p,**kw:pristine[p],"_digest_archive":digest,
                "run":lambda *a:self.fail("must not fall back to gh")
            }):
                with self.assertRaisesRegex(ValueError,"changed during verification"):
                    D["verify_release"](root,self.p,handoff=(path,A["sha"](data[path])))

    def test_archive_guard_hashes_bytes_and_rejects_aliases(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()
            path=root/"archive"
            path.write_bytes(b"archive-body")
            path.chmod(0o600)
            lst,fst=Path.lstat,os.fstat
            def trusted(s,mode):
                return SimpleNamespace(st_dev=s.st_dev,st_ino=s.st_ino,st_mode=mode,st_uid=0,
                                       st_nlink=s.st_nlink,st_size=s.st_size,st_mtime_ns=s.st_mtime_ns,
                                       st_ctime_ns=s.st_ctime_ns)
            def tl(p):
                s=lst(p)
                return trusted(s,s.st_mode if p==path else (s.st_mode&~0o022))
            with patch.object(Path,"lstat",tl),patch.object(os,"fstat",lambda fd:trusted(fst(fd),fst(fd).st_mode)):
                self.assertEqual(D["_digest_archive"](path,len(b"archive-body")),A["sha"](b"archive-body"))
                with self.assertRaises(ValueError):D["_digest_archive"](path,1)
                alias=root/"alias"
                alias.symlink_to(path)
                with self.assertRaises(ValueError):D["_digest_archive"](alias,len(b"archive-body"))
                alias.unlink()
                os.link(path,alias)
                with self.assertRaises(ValueError):D["_digest_archive"](path,len(b"archive-body"))

    def test_partial_handoff_setting_does_not_fail_open_to_host_gh(self):
        key="CRAFT_TEST_GATE_VERIFIED_HANDOFF_FILE"
        pin="CRAFT_TEST_GATE_VERIFIED_HANDOFF_SHA256"
        with patch.dict(os.environ,{},clear=True):
            self.assertIsNone(D["verified_handoff_args"]())
        with patch.dict(os.environ,{key:"/operator/trusted-handoff"},clear=True):
            with self.assertRaises(ValueError):D["verified_handoff_args"]()
        with patch.dict(os.environ,{key:"/operator/trusted-handoff",pin:"0"*64},clear=True):
            self.assertEqual(D["verified_handoff_args"](),(Path("/operator/trusted-handoff"),"0"*64))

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
