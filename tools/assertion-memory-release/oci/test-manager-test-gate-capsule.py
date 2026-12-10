import gzip
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
A = runpy.run_path(str(HERE / "coolify/bootstrap/manager/manager-test-gate-capsule.py"))
M = runpy.run_path(str(HERE / "test-manager-release-archive.py"))
SOURCE=M["SOURCE"]
TAG=M["TAG"]
PAYLOAD=M["PAYLOAD"]

class CapsuleAuthority(unittest.TestCase):
    def setUp(self):
        self.path=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cap=self.path/A["ASSET"]
        self.manager=self.path/A["ARCHIVE"]
        self.transfer=M["ManagerArchive"]().make_archive(self.manager)
        self.verify=M["archive"].verify
        self.files={"gateway.py":b"pinned fixture","render_systemd.py":b"fixture renderer","requirements.txt":b"fixture requirements"}
        self.manifest={"schema":A["SCHEMA"],"stage":"test","service":"craft-codex-base-test.service",
                       "socket":"craft-codex-base-test.socket","source":SOURCE,
                       "files":{k:A["sha"](v) for k,v in self.files.items()}}
    def make(self, *, files=None, manifest=None, extra=None):
        files=self.files if files is None else files
        manifest=self.manifest if manifest is None else manifest
        with tarfile.open(self.cap,"w:gz",format=tarfile.USTAR_FORMAT) as tar:
            for name,data in [("manifest.json",json.dumps(manifest).encode()),*files.items()]:
                info=tarfile.TarInfo(name);info.size=len(data);info.mode=0o644
                tar.addfile(info,io.BytesIO(data))
            if extra is not None: tar.addfile(extra)
    def receipt(self,*extra):
        return self.verify(self.manager,SOURCE,TAG,PAYLOAD,self.transfer,"23",*extra)
    def assets(self,receipt,pending):
        pairs={A["ARCHIVE"]:self.transfer}
        if "gate_test_capsule" in receipt:
            pairs[A["ASSET"]]=receipt["gate_test_capsule"]["transfer_sha256"]
        if not pending:pairs[A["RECEIPT"]]="4"*64
        return [{"id":i,"name":k,"digest":"sha256:"+v,"state":"uploaded"} for i,(k,v) in enumerate(pairs.items(),1)]
    def release(self,assets,pending):
        return dict(id=23,tag_name=TAG,target_commitish=SOURCE,draft=pending,prerelease=False,
                    immutable=not pending,published_at=None if pending else "fixture",assets=assets)
    def test_stock_receipt_unchanged_and_exact_capsule_addition(self):
        legacy=self.receipt()
        self.assertNotIn("gate_test_capsule",legacy)
        self.assertFalse(A["local"](self.path,legacy))
        A["final_assets"](self.release(self.assets(legacy,False),False),legacy,"4"*64)
        self.make()
        receipt=self.receipt(self.cap)
        cap=receipt.pop("gate_test_capsule")
        self.assertEqual(receipt,legacy)
        self.assertEqual(cap["source_sha"],SOURCE)
        self.assertEqual(cap["manifest_sha256"],A["sha"](json.dumps(self.manifest).encode()))
        self.assertEqual(cap["transfer_sha256"],A["sha"](self.cap.read_bytes()))
        receipt.update(gate_test_capsule=cap)
        self.assertTrue(A["local"](self.path,receipt))
        for pending in (True,False):
            A["final_assets"](self.release(self.assets(receipt,pending),pending),receipt,"4"*64,pending=pending)
    def test_corruption_cross_scope_and_orphan_rejected(self):
        self.make()
        receipt=self.receipt(self.cap)
        with self.assertRaises(ValueError):A["local"](self.path,self.receipt())
        for changes in (dict(files=dict(self.files,**{"gateway.py":b"corrupted"})),
                        dict(manifest=dict(self.manifest,stage="prod")),
                        dict(manifest=dict(self.manifest,source="f"*40))):
            self.make(**changes)
            with self.assertRaises(ValueError):A["local"](self.path,receipt)
        self.cap.unlink()
        with self.assertRaises(ValueError):A["local"](self.path,receipt)
    def test_tar_member_links_duplicates_extra_paths_and_hidden_archive_rejected(self):
        for name in ("gateway.py","../outside","private/secret"):
            extra=tarfile.TarInfo(name);extra.type=tarfile.SYMTYPE;extra.linkname="/private"
            self.make(extra=extra)
            with self.assertRaises(ValueError):self.receipt(self.cap)
        self.make()
        raw=gzip.decompress(self.cap.read_bytes())
        self.cap.write_bytes(gzip.compress(raw+raw))
        with self.assertRaises(ValueError):self.receipt(self.cap)
    def test_finalize_refuses_wrong_asset_shape(self):
        self.make()
        receipt=self.receipt(self.cap)
        clean=self.assets(receipt,False)
        for assets in (clean[:-1], [*clean,clean[0]], [*clean,{**clean[0],"name":"unknown"}],
                        [{**clean[0],"digest":"sha256:"+"a"*64},*clean[1:]]):
            with self.assertRaises(ValueError):A["final_assets"](self.release(assets,False),receipt,"4"*64)

    @unittest.skipUnless(shutil.which("jq") and shutil.which("sha256sum"),"stock finalizer needs jq and sha256sum")
    def test_real_shell_finalizer_with_fake_github_transport(self):
        fake = r"""import hashlib,json,os
from pathlib import Path
import sys
from urllib.parse import urlsplit, parse_qs
app=Path(sys.argv[0]).name
root=Path(os.environ["FAKE_STATE"])
state=json.loads((root/"state.json").read_text())
args=sys.argv[1:]
def log(s):
    with (root/"actions").open("a") as f:f.write(s+"\n")
def save(): (root/"state.json").write_text(json.dumps(state))
if app=="git":
    if args[0]=="ls-remote":sys.exit(2)
    if args[0]=="rev-parse":print(os.environ["SOURCE_SHA"])
elif app=="gh":
    if args[:2]==["attestation","verify"]:
        name=Path(args[2]).name
        log("verify:"+name)
        assert args[args.index("--signer-digest")+1]==os.environ["SOURCE_SHA"]
        assert args[args.index("--source-ref")+1]=="refs/heads/main"
        if name==os.environ.get("FAKE_DENIED",""):sys.exit(1)
    elif args[0]=="api":
        endpoint=next(a for a in args if a.startswith("repos/"))
        if endpoint=="repos/Bonzar/craft":print("false")
        elif "/git/ref/tags/" in endpoint:print("HTTP/2.0 404 Not Found");sys.exit(1)
        elif "/releases/assets/" in endpoint:
            ident=int(endpoint.rsplit("/",1)[1])
            name=next(a["name"] for a in state["assets"] if a["id"]==ident)
            data=(root/name).read_bytes()
            if name==os.environ.get("FAKE_CORRUPT",""):data+=b"corrupted"
            sys.stdout.buffer.write(data)
        else:
            if "PATCH" in args:
                log("publish")
                state.update(draft=False,immutable=True,published_at="fixture");save()
            print(json.dumps(state))
elif app=="curl":
    url=urlsplit(args[-1])
    name=parse_qs(url.query).get("name",[url.path.rsplit("/",1)[1]])[0]
    if url.netloc=="uploads.github.com":
        data=Path(args[args.index("--data-binary")+1][1:]).read_bytes()
        (root/name).write_bytes(data)
        record=dict(name=name,id=len(state["assets"])+1,state="uploaded",digest="sha256:"+hashlib.sha256(data).hexdigest())
        state["assets"].append(record);save()
        log("upload:"+name);print(json.dumps(record))
    else:
        sys.stdout.buffer.write((root/name).read_bytes())
"""
        bin_dir=self.path/"bin"
        bin_dir.mkdir()
        for name in ("gh","curl","git"):
            carrier=bin_dir/name
            carrier.write_text(f"#!{sys.executable}\n"+fake)
            carrier.chmod(0o700)
        for case in ("legacy","capsule","bad_attestation","modified_after_upload"):
            with self.subTest(case=case):
                state_dir=self.path/case
                state_dir.mkdir()
                state=self.release([],True)
                state.update(target_commitish=SOURCE,published_at=None)
                (state_dir/"state.json").write_text(json.dumps(state))
                receipt=self.receipt()
                if case!="legacy":
                    self.make()
                    receipt=self.receipt(self.cap)
                elif self.cap.exists():
                    self.cap.unlink()
                (self.path/A["RECEIPT"]).write_text(json.dumps(receipt))
                env=os.environ | dict(PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_STATE=str(state_dir),
                    GH_TOKEN="synthetic-test-only",GITHUB_REPOSITORY="Bonzar/craft",GITHUB_REF="refs/heads/main",
                    GITHUB_REF_PROTECTED="true",GITHUB_EVENT_NAME="push",GITHUB_RUN_ATTEMPT="1",
                    GITHUB_SHA=SOURCE,SOURCE_SHA=SOURCE,PRODUCT="manager",DRAFT_RELEASE_ID="23",
                    RELEASE_TAG=TAG,MANAGER_IMMUTABLE_POLICY_VERIFIED="true",
                    FAKE_DENIED=A["ASSET"] if case=="bad_attestation" else "",
                    FAKE_CORRUPT=A["ASSET"] if case=="modified_after_upload" else "")
                proc=subprocess.run(["bash",str(HERE/"seal-manager-draft.sh"),str(self.path)],
                                    env=env,capture_output=True,text=True,timeout=10)
                self.assertTrue((state_dir/"actions").is_file(),proc.stderr); events=(state_dir/"actions").read_text().splitlines()
                if case in ("legacy","capsule"):
                    self.assertEqual(proc.returncode,0,proc.stderr)
                    expected=[A["ARCHIVE"],A["RECEIPT"]]+([A["ASSET"]] if case=="capsule" else [])
                    self.assertEqual([e.removeprefix("verify:") for e in events if e.startswith("verify:")],expected)
                    self.assertEqual(events.count("publish"),1)
                else:
                    self.assertNotEqual(proc.returncode,0)
                    self.assertNotIn("publish",events)
                    if case=="bad_attestation":
                        self.assertFalse(any(e.startswith("upload:") for e in events))

if __name__=="__main__": unittest.main()
