"""Exercise the stock immutable archive finalizer with fake GitHub transport."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
A = runpy.run_path(str(HERE / "verify-manager-release-inventory.py"))
M = runpy.run_path(str(HERE / "test-manager-release-archive.py"))
SOURCE, TAG, PAYLOAD = (M[k] for k in ("SOURCE", "TAG", "PAYLOAD"))


class StockManagerFinalizer(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.release_dir = self.path / "manager-release"
        self.release_dir.mkdir()
        archive = self.release_dir / A["ARCHIVE"]
        transfer = M["ManagerArchive"]().make_archive(archive)
        self.receipt = M["archive"].verify(archive, SOURCE, TAG, PAYLOAD, transfer, "23")

    @staticmethod
    def release(assets, pending):
        return dict(id=23, tag_name=TAG, target_commitish=SOURCE, draft=pending, prerelease=False,
                    immutable=not pending, published_at=None if pending else "fixture", assets=assets)

    def test_only_signed_stock_assets(self):
        receipt_hash = "4" * 64
        expected = [
            dict(id=1, name=A["ARCHIVE"], digest="sha256:" + self.receipt["transfer_sha256"], state="uploaded"),
            dict(id=2, name=A["RECEIPT"], digest="sha256:" + receipt_hash, state="uploaded"),
        ]
        check = A["release_assets"]
        check(self.release(expected[:1], True), self.receipt, receipt_hash, pending=True)
        check(self.release(expected, False), self.receipt, receipt_hash, pending=False)
        for assets in (expected[:1], [*expected, expected[0]],
                       [*expected, {**expected[0], "name": "third-release-asset"}],
                       [{**expected[0], "digest": "sha256:" + "a" * 64}, expected[1]],
                       [expected[0], {**expected[1], "id": expected[0]["id"]}]):
            with self.subTest(assets=assets), self.assertRaises(ValueError):
                check(self.release(assets, False), self.receipt, receipt_hash, pending=False)
        with self.assertRaises(ValueError):
            A["check_receipt"]({**self.receipt, "gate_test_capsule": {}})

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

        for case in ("stock", "unexpected_local_asset", "bad_attestation", "modified_after_upload"):
            with self.subTest(case=case):
                state_dir = self.path / case
                state_dir.mkdir()
                (state_dir / "state.json").write_text(json.dumps(self.release([], True)))
                (self.release_dir / A["RECEIPT"]).write_text(json.dumps(self.receipt))
                extra = self.release_dir / "third-release-asset"
                if case == "unexpected_local_asset":
                    extra.write_text("not an authorized release subject")
                env = os.environ | dict(PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_STATE=str(state_dir),
                    GH_TOKEN="synthetic-test-only", GITHUB_REPOSITORY="Bonzar/craft", GITHUB_REF="refs/heads/main",
                    GITHUB_REF_PROTECTED="true", GITHUB_EVENT_NAME="push", GITHUB_RUN_ATTEMPT="1",
                    GITHUB_SHA=SOURCE, SOURCE_SHA=SOURCE, PRODUCT="manager", DRAFT_RELEASE_ID="23",
                    RELEASE_TAG=TAG, MANAGER_IMMUTABLE_POLICY_VERIFIED="true",
                    FAKE_DENIED=A["RECEIPT"] if case == "bad_attestation" else "",
                    FAKE_CORRUPT=A["ARCHIVE"] if case == "modified_after_upload" else "")
                proc = subprocess.run(["bash", str(HERE / "seal-manager-draft.sh"), str(self.release_dir)],
                                      env=env, capture_output=True, text=True, timeout=10)
                extra.unlink(missing_ok=True)
                logfile = state_dir / "actions"
                events = logfile.read_text().splitlines() if logfile.exists() else []
                if case == "stock":
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    expected = [A["ARCHIVE"], A["RECEIPT"]]
                    for prefix in ("verify:", "upload:"):
                        self.assertEqual([e.removeprefix(prefix) for e in events if e.startswith(prefix)], expected)
                    self.assertEqual(events.count("publish"), 1)
                else:
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertNotIn("publish", events)
                    if case in ("bad_attestation", "unexpected_local_asset"):
                        self.assertFalse(any(e.startswith("upload:") for e in events))
                if case == "unexpected_local_asset":
                    self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()
