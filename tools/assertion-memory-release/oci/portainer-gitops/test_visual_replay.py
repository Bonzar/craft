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
