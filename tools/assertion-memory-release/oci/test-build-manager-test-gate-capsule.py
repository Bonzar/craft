import gzip
import io
import os
from pathlib import Path
import runpy
import subprocess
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
    def test_optional_workflow_only_in_existing_manager_publish_and_same_attester(self):
        stack=(ROOT/".github/workflows/release-please.yml").read_text()
        nested=(ROOT/".github/workflows/release-craft-service.yml").read_text()
        self.assertIn("manager_test_gate_capsule_source:\n        type: string\n        default: ''",nested)
        line=next(line for line in stack.splitlines() if "manager_test_gate_capsule_source:" in line)
        self.assertIn("matrix.service.product == 'manager'",line)
        self.assertIn("vars.CRAFT_MANAGER_TEST_GATE_CAPSULE_SOURCE_SHA == needs.discover.outputs.manager_source_sha",line)
        before,gap=nested.split("  finalize_manager_archive:",1)
        manager,_=gap.split("\n  promote:",1)
        self.assertNotIn("build-manager-test-gate-capsule.py",before)
        self.assertIn('if [[ -n "$TEST_GATE_CAPSULE_SOURCE" ]]; then',manager)
        for guard in ('"$GITHUB_REF_PROTECTED" == true','"$GITHUB_RUN_ATTEMPT" == 1',
                      '"$GITHUB_SHA" == "$SOURCE_SHA"','"$TEST_GATE_CAPSULE_SOURCE" == "$SOURCE_SHA"',
                      '--source "$SOURCE_SHA" --stage test'):
            self.assertIn(guard,manager)
        self.assertEqual(manager.count("uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6"),1)
        self.assertIn('${{ steps.manager_capsule.outputs.subject }}',manager)
        self.assertIn('"${capsule[@]}"',manager)
        self.assertNotIn("systemctl",manager)
        self.assertNotIn("host mount",manager)

if __name__=="__main__":unittest.main()
