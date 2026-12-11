"""Network-free execution of the actual replay script with stock JSON/hash tools."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class VisualReplayTest(unittest.TestCase):
    def test_verification_precedes_fixed_visual_writer(self):
        source = "a" * 40
        tag = "assertion-memory-visual-v7.3.0"
        digest = "sha256:" + "b" * 64
        image = "ghcr.io/bonzar/assertion-memory-visual@" + digest
        here = Path(__file__).parent
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ops = root / "gitops"
            ops.mkdir()
            shutil.copy(here / "replay-visual-test.sh", ops)
            for script, event in (("verify-final-release.sh", "release-tag"),
                                  ("verify-public-release-image.sh", "image-metadata")):
                (root / script).write_text(f'echo {event} >> "$TRACE"\n')
            (ops / "advance.py").write_text(
                "import os,sys\nwith open(os.environ['TRACE'],'a') as f: "
                "f.write('advance '+ ' '.join(sys.argv[1:])+'\\n')\n")
            gh = root / "gh"
            gh.write_text("""#!/bin/bash
set -eu
case "$1:$2" in
api:repos/Bonzar/craft/releases/tags/*) cat "$FIXTURE/release" ;;
api:repos/Bonzar/craft/releases/assets/2) cat "$FIXTURE/receipt" ;;
api:--paginate) echo "$TEST_TAG" ;;
attestation:verify)
  [[ "$*" == *"--source-digest $TEST_SOURCE"* &&
     "$*" == *"--source-ref refs/heads/main"* ]]
  if [[ "$3" == oci://* ]]; then want=prepare-craft-release-image; event=oci-signature
  else want=release-craft-service; event=receipt-signature; fi
  [[ "$*" == *"--signer-workflow Bonzar/craft/.github/workflows/$want.yml"* ]]
  echo "$event" >> "$TRACE"
  [[ "$event" != "${REJECT_SIGNATURE:-}" ]]
  ;;
*) exit 63 ;;
esac
""")
            gh.chmod(0o755)
            trace = root / "trace"
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", GH_TOKEN="synthetic",
                       GITHUB_REPOSITORY="Bonzar/craft", GITHUB_REF="refs/heads/main",
                       GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF_PROTECTED="true",
                       GITHUB_RUN_ATTEMPT="1", TEST_GITOPS_READY="true", FIXTURE=str(root),
                       TRACE=str(trace), TEST_TAG=tag, TEST_SOURCE=source)
            receipt = dict(schema_version=1, repo="Bonzar/craft", product="visual",
                           release_tag=tag, source_sha=source, draft_release_id=1,
                           anonymous_pull="PASS", image=image, image_digest=digest)

            def run(*, changes=None, receipt_changes=None, tag_input=tag, immutable=True,
                    corrupt=False):
                trace.write_text("")
                raw = json.dumps(dict(receipt, **(receipt_changes or {}))).encode()
                (root / "receipt").write_bytes(raw)
                (root / "release").write_text(json.dumps(dict(
                    id=1, tag_name=tag, target_commitish=source, draft=False, prerelease=False,
                    published_at="fixture", immutable=immutable, assets=[
                        dict(id=2, name="craft-oci-receipt.json", state="uploaded",
                             digest="sha256:" + ("0" * 64 if corrupt else hashlib.sha256(raw).hexdigest()))])))
                result = subprocess.run(["bash", str(ops / "replay-visual-test.sh"), tag_input],
                                        env=dict(env, **(changes or {})), capture_output=True)
                return result, trace.read_text().splitlines()

            ok, events = run()
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(events, ["receipt-signature", "release-tag", "oci-signature",
                                      "image-metadata", f"advance visual {tag} {source} {image}"])
            for case in (
                {"changes": {"TEST_GITOPS_READY": "false"}},
                {"changes": {"GITHUB_REF": "refs/heads/not-main"}},
                {"changes": {"GITHUB_EVENT_NAME": "pull_request"}},
                {"changes": {"GITHUB_RUN_ATTEMPT": "2"}},
                {"tag_input": "assertion-memory-v9.2.12"},
                {"tag_input": "assertion-memory-visual-v7.2.1"},
                {"immutable": False},
                {"corrupt": True},
                {"receipt_changes": {"product": "base"}},
                {"receipt_changes": {"source_sha": "c" * 40}},
                {"changes": {"REJECT_SIGNATURE": "receipt-signature"}},
                {"changes": {"REJECT_SIGNATURE": "oci-signature"}},
                {"changes": {"TEST_TAG": "assertion-memory-visual-v8.0.0"}},
            ):
                with self.subTest(case=case):
                    refused, events = run(**case)
                    self.assertNotEqual(refused.returncode, 0)
                    self.assertFalse(any(event.startswith("advance ") for event in events))

class VisualJobRetryTest(unittest.TestCase):
    def test_receipt_is_immutable_and_matches_original_job(self):
        source, tag, release_id = "a" * 40, "assertion-memory-visual-v7.3.0", 77
        digest = "sha256:" + "b" * 64
        image = "ghcr.io/bonzar/assertion-memory-visual@" + digest
        receipt = dict(schema_version=1, repo="Bonzar/craft", product="visual",
                       release_tag=tag, source_sha=source, draft_release_id=release_id,
                       image=image, image_digest=digest, anonymous_pull="PASS")
        release = dict(tag_name=tag, target_commitish=source, id=release_id, immutable=True,
                       draft=False, prerelease=False, published_at="2026-12-10T00:00:00Z")
        script = Path(__file__).with_name("check-visual-retry.sh")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            gh = p / "gh"
            gh.write_text('#!/bin/bash\ncase "$2" in\n */tags/*) cat "$FIXTURE/release";;\n */assets/9) cat "$FIXTURE/receipt";;\n *) exit 87;;\nesac\n')
            gh.chmod(0o700)
            env = dict(os.environ, PATH=str(p) + os.pathsep + os.environ["PATH"],
                       FIXTURE=tmp, GITHUB_REPOSITORY="Bonzar/craft", GITHUB_REF="refs/heads/main",
                       GITHUB_REF_PROTECTED="true", GITHUB_EVENT_NAME="pull_request", GITHUB_RUN_ATTEMPT="2",
                       GITHUB_SHA=source, SOURCE_SHA=source, RELEASE_TAG=tag,
                       ORIGINAL_RELEASE_ID=str(release_id), IMAGE=image)
            for name, receipt_change, release_change, env_change, expected in [
                ("exact", {}, {}, {}, 0),
                ("wrong product", {"product": "base"}, {}, {}, 1),
                ("wrong image", {"image": "other"}, {}, {}, 1),
                ("wrong source", {"source_sha": "c" * 40}, {}, {}, 1),
                ("wrong release id", {}, {"id": 78}, {}, 1),
                ("mutable", {}, {"immutable": False}, {}, 1),
                ("bad asset hash", {}, {"assets": [{"id": 9, "name": "craft-oci-receipt.json",
                                                    "state": "uploaded", "digest": "sha256:" + "0" * 64}]}, {}, 1),
                ("first attempt", {}, {}, {"GITHUB_RUN_ATTEMPT": "1"}, 1),
                ("wrong ref", {}, {}, {"GITHUB_REF": "refs/heads/other"}, 1),
            ]:
                with self.subTest(name=name):
                    raw = json.dumps(receipt | receipt_change).encode()
                    (p / "receipt").write_bytes(raw)
                    asset = dict(id=9, name="craft-oci-receipt.json", state="uploaded",
                                 digest="sha256:" + hashlib.sha256(raw).hexdigest())
                    (p / "release").write_text(json.dumps((release | {"assets": [asset]}) | release_change))
                    result = subprocess.run(["bash", str(script)], env=env | env_change, capture_output=True)
                    self.assertEqual(result.returncode == 0, expected == 0, result.stderr.decode())
