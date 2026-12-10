import gzip
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
B=runpy.run_path(str(HERE/"build-manager-test-gate-capsule.py"))
A=B["AUTH"]

class Producer(unittest.TestCase):
    def setUp(self):
        self.dir=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo=self.dir/"repo"
        self.repo.mkdir()
        self.git("init","-q")
        self.source_dir=self.repo/B["PREFIX"]
        self.source_dir.mkdir(parents=True)
        self.files={"gateway.py": b"fixture\n","render_systemd.py":b"fixture renderer\n","requirements.txt":b"fixture pin\n"}
        for name,data in self.files.items():(self.source_dir/name).write_bytes(data)
        self.commit()
    def git(self,*args):
        return subprocess.check_output(["git","-C",str(self.repo),*args]).decode().strip()
    def commit(self):
        self.git("add","-A")
        self.git("-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture")
        self.pin=self.git("rev-parse","HEAD")
    def test_deterministic_archive_reads_git_objects_not_dirty_checkout(self):
        first=B["build"](self.repo,self.pin,"test")
        (self.source_dir/"gateway.py").write_bytes(b"dirty untrusted source")
        os.utime(self.source_dir/"render_systemd.py",(12345,12345))
        second=B["build"](self.repo,self.pin,"test")
        self.assertEqual(first,second)
        dest=self.dir/A["ASSET"]
        dest.write_bytes(first)
        self.assertEqual(A["inspect"](dest,self.pin)["transfer_sha256"],A["sha"](first))
        with tarfile.open(fileobj=io.BytesIO(gzip.decompress(first)),mode="r:") as t:
            self.assertEqual([m.name for m in t],sorted((*self.files,"manifest.json")))
            for name,body in self.files.items():
                m=t.getmember(name)
                self.assertEqual((m.uid,m.gid,m.mode,m.mtime),(0,0,0o644,0))
                with t.extractfile(m) as f:self.assertEqual(f.read(),body)
    def test_reject_wrong_sha_stage_or_symlink_even_with_new_valid_commit(self):
        old=self.pin
        (self.source_dir/"gateway.py").write_bytes(b"new bytes")
        self.commit()
        for source,stage in ((old,"test"),("main","test"),(self.pin,"prod")):
            with self.subTest(source=source,stage=stage),self.assertRaises(ValueError):B["build"](self.repo,source,stage)
        (self.source_dir/"gateway.py").unlink()
        (self.source_dir/"gateway.py").symlink_to("/unsafe")
        self.commit()
        with self.assertRaises(ValueError):B["build"](self.repo,self.pin,"test")
    def test_exact_policy_from_commit_and_stale_or_absent_stock(self):
        tag="craft-platform-manager-v1.10.0"
        self.assertIsNone(self.select(tag))
        path=self.policy(tag)
        path.write_text("uncommitted checkout must not decide")
        self.assertEqual(self.select(tag),self.files)
        self.assertIsNone(self.select("craft-platform-manager-v1.11.0"))
    def context(self):
        return dict(PRODUCT="manager",GITHUB_REPOSITORY="Bonzar/craft",GITHUB_EVENT_NAME="push",
                    GITHUB_REF="refs/heads/main",GITHUB_REF_PROTECTED="true",GITHUB_RUN_ATTEMPT="1",
                    GITHUB_SHA=self.pin)
    def select(self,tag,**overrides):
        return B["checked_policy"](self.repo,self.pin,"test",tag,self.context()|overrides)
    def policy(self,tag,**overrides):
        path=self.repo/B["POLICY_PATH"]
        path.parent.mkdir(parents=True,exist_ok=True)
        doc=dict(tag=tag,stage="test",schema=A["SCHEMA"],files={n:A["sha"](v) for n,v in self.files.items()})
        path.write_text(json.dumps(doc|overrides))
        self.commit()
        return path
    def test_policy_rejects_wrong_scope_schema_files_and_non_first_protected_push(self):
        tag="craft-platform-manager-v1.10.0"
        for overrides in (dict(stage="prod"),dict(schema="unknown"),dict(files={}),dict(extra=1)):
            self.policy(tag,**overrides)
            with self.assertRaises(ValueError): self.select(tag)
        self.policy(tag)
        for overrides in (dict(PRODUCT="base"),dict(GITHUB_EVENT_NAME="workflow_dispatch"),
                          dict(GITHUB_RUN_ATTEMPT="2"),dict(GITHUB_REF="refs/heads/fork"),
                          dict(GITHUB_REF_PROTECTED="false"),dict(GITHUB_REPOSITORY="foreign/craft"),
                          dict(GITHUB_SHA="0"*40)):
            with self.assertRaises(ValueError): self.select(tag,**overrides)
        (self.source_dir/"gateway.py").write_bytes(b"unexpected source change")
        self.commit()
        with self.assertRaises(ValueError): self.select(tag)
    def test_cli_stock_absent_and_existing_asset_is_not_overwritten(self):
        tag="craft-platform-manager-v1.10.0"
        dest=self.dir/A["ASSET"]
        def run():
            return subprocess.run([sys.executable,str(HERE/"build-manager-test-gate-capsule.py"),
                                   "--repo",str(self.repo),"--source",self.pin,"--stage","test",
                                   "--release-tag",tag,"--out",str(dest)],env=os.environ|self.context(),
                                  capture_output=True,check=False)
        self.assertEqual(run().returncode,0)
        self.assertFalse(dest.exists())
        self.policy(tag)
        self.assertEqual(run().returncode,0)
        digest=A["sha"](dest.read_bytes())
        self.assertEqual(A["inspect"](dest,self.pin)["transfer_sha256"],digest)
        self.assertNotEqual(run().returncode,0)
        self.assertEqual(A["sha"](dest.read_bytes()),digest)
    def test_optional_workflow_only_in_existing_manager_publish_and_same_attester(self):
        stack=(ROOT/".github/workflows/release-please.yml").read_text()
        nested=(ROOT/".github/workflows/release-craft-service.yml").read_text()
        self.assertNotIn("CRAFT_MANAGER_TEST_GATE_CAPSULE_SOURCE_SHA",stack)
        self.assertNotIn("manager_test_gate_capsule_source",nested)
        before,gap=nested.split("  finalize_manager_archive:",1)
        manager,_=gap.split("\n  promote:",1)
        self.assertNotIn("build-manager-test-gate-capsule.py",before)
        self.assertIn('if [[ -f "$capsule_path" ]]; then',manager)
        self.assertIn('--source "$SOURCE_SHA" --stage test --release-tag "$RELEASE_TAG"',manager)
        self.assertLess(manager.index("require-draft.sh"),manager.index("build-manager-test-gate-capsule.py"))
        self.assertLess(manager.index("build-manager-test-gate-capsule.py"),manager.index("actions/attest@"))
        self.assertEqual(manager.count("uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6"),1)
        self.assertIn('${{ steps.manager_capsule.outputs.subject }}',manager)
        self.assertIn('"${capsule[@]}"',manager)
        self.assertNotIn("systemctl",manager)
        self.assertNotIn("host mount",manager)

if __name__=="__main__":unittest.main()
