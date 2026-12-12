"""Network-free execution of the actual replay script with stock JSON/hash tools."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class BaseReplayTest(unittest.TestCase):
    def test_native_retry_checks_the_exact_original_receipt(self):
        source = "a" * 40
        tag = "assertion-memory-v7.3.0"
        digest = "sha256:" + "b" * 64
        image = "ghcr.io/bonzar/assertion-memory@" + digest
        here = Path(__file__).parent
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ops = root / "gitops"
            ops.mkdir()
            shutil.copy(here / "check-base-retry.sh", ops)
            shutil.copy(here / "verify-attested-base.sh", ops)
            shutil.copy(here / "replay-base-test.sh", ops)
            shutil.copy(here / "admit-base-test.sh", ops)
            shutil.copy(here / "base-test-target.sh", ops)
            (ops / "advance.py").write_text(
                "import sys,os\nwith open(os.environ['TRACE'],'a') as f: "
                "f.write('advance ' + ' '.join(sys.argv[1:]) + '\\n')\n")
            git = root / "git"
            git.write_text("""#!/bin/bash
set -eu
[[ "$*" == "merge-base --is-ancestor $TEST_SOURCE $GITHUB_SHA" ]]
echo ancestry >> "$TRACE"
[[ "${REJECT_ANCESTRY:-}" != true ]]
""")
            git.chmod(0o755)
            for script, event in (("verify-final-release.sh", "release-tag"),
                                  ("verify-public-release-image.sh", "image-metadata")):
                (root / script).write_text(f'echo {event} >> "$TRACE"\n')
            gh = root / "gh"
            gh.write_text("""#!/bin/bash
set -eu
case "$1:$2" in
api:repos/Bonzar/craft/releases/tags/*) cat "$FIXTURE/release" ;;
api:repos/Bonzar/craft/releases/assets/2) cat "$FIXTURE/receipt" ;;
api:repos/Bonzar/craft/branches/delivery%2Fportainer%2Fbase-test)
  echo branch >> "$TRACE"
  cat "$FIXTURE/branch" ;;
api:--paginate)
  case "${4:-}" in
    *rules/branches/delivery%2Fportainer%2Fbase-test*)
      echo rules >> "$TRACE"
      cat "$FIXTURE/rules" ;;
    *) cat "$FIXTURE/pages" ;;
  esac ;;

attestation:verify)
  [[ "$*" == *"--source-digest $TEST_SOURCE"* &&
     "$*" == *"--signer-digest $TEST_SOURCE"* &&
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
                       GITHUB_EVENT_NAME="pull_request", GITHUB_REF_PROTECTED="true",
                       GITHUB_RUN_ATTEMPT="2", GITHUB_SHA=source, SOURCE_SHA=source,
                       ORIGINAL_RELEASE_ID="1", IMAGE=image, FIXTURE=str(root),
                       TRACE=str(trace), TEST_TAG=tag, TEST_SOURCE=source)
            receipt = dict(schema_version=1, repo="Bonzar/craft", product="base",
                           release_tag=tag, source_sha=source, draft_release_id=1,
                           anonymous_pull="PASS", image=image, image_digest=digest)

            def run(*, changes=None, receipt_changes=None, tag_input=tag, immutable=True,
                    corrupt=False, pages=None, replay=False, verify=False, branch=None, rules=None):
                trace.write_text("")
                (root / "branch").write_text(json.dumps(branch if branch is not None else
                    dict(name="delivery/portainer/base-test", protected=True, commit={"sha": "9" * 40})))
                (root / "rules").write_text(json.dumps(rules if rules is not None else
                    [[{"type": "deletion"}, {"type": "non_fast_forward"}]]))
                published = lambda t, **extra: dict(
                    tag_name=t, immutable=True, draft=False, prerelease=False,
                    published_at="fixture") | extra
                cases = [[published("assertion-memory-v7.2.12"), published(tag)], [
                    published("assertion-memory-visual-v200.0.0"),
                    published("assertion-memory-v100.0.0", prerelease=True),
                    published("assertion-memory-v500.0.0", immutable=False),
                    published("assertion-memory-v999.0.0", published_at=None)]]
                (root / "pages").write_text(json.dumps(cases if pages is None else pages))
                raw = json.dumps(dict(receipt, **(receipt_changes or {}))).encode()
                (root / "receipt").write_bytes(raw)
                (root / "release").write_text(json.dumps(dict(
                    id=1, tag_name=tag, target_commitish=source, draft=False, prerelease=False,
                    published_at="fixture", immutable=immutable, assets=[
                        dict(id=2, name="craft-oci-receipt.json", state="uploaded",
                             digest="sha256:" + ("0" * 64 if corrupt else hashlib.sha256(raw).hexdigest()))])))
                script = "replay-base-test.sh" if replay else "check-base-retry.sh"
                if verify:
                    script = "verify-attested-base.sh"
                command = ["bash", str(ops / script)]
                run_env = dict(env, RELEASE_TAG=tag_input)
                if replay or verify:
                    command.append(tag_input)
                if replay:
                    run_env.update(GITHUB_EVENT_NAME="workflow_dispatch",
                                   GITHUB_SHA="c" * 40)
                result = subprocess.run(command, env=run_env | (changes or {}), capture_output=True)
                return result, trace.read_text().splitlines()

            ok, events = run()
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(events, ["receipt-signature", "release-tag", "oci-signature",
                                      "image-metadata"])
            prod_retry = dict(GITHUB_EVENT_NAME="workflow_run", GITHUB_JOB="promote_base_prod")
            ok, events = run(verify=True, changes=prod_retry)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(events, ["receipt-signature", "release-tag", "oci-signature",
                                      "image-metadata"])
            for change in (dict(GITHUB_JOB="prepare_base_prod"), dict(GITHUB_RUN_ATTEMPT="0"),
                           dict(GITHUB_REF_PROTECTED="false")):
                refused, events = run(verify=True, changes=prod_retry | change)
                self.assertNotEqual(refused.returncode, 0)
                self.assertEqual(events, [])
            for case in (
                {"changes": {"ORIGINAL_RELEASE_ID": "9"}},
                {"changes": {"IMAGE": "ghcr.io/bonzar/assertion-memory@sha256:" + "e" * 64}},
                {"changes": {"SOURCE_SHA": "f" * 40}},
                {"changes": {"GITHUB_SHA": "f" * 40}},
                {"changes": {"GITHUB_REF": "refs/heads/not-main"}},
                {"changes": {"GITHUB_REF_PROTECTED": "false"}},
                {"changes": {"GITHUB_REPOSITORY": "Elsewhere/craft"}},
                {"changes": {"GITHUB_EVENT_NAME": "workflow_dispatch"}},
                {"changes": {"GITHUB_RUN_ATTEMPT": "1"}},
                {"tag_input": "assertion-memory-visual-v7.3.2"},
                {"tag_input": "assertion-memory-v7.2.1"},
                {"immutable": False},
                {"corrupt": True},
                {"receipt_changes": {"product": "visual"}},
                {"receipt_changes": {"image": "ghcr.io/bonzar/assertion-memory-visual@" + digest}},
                {"receipt_changes": {"image_digest": "sha256:" + "d" * 64}},
                {"receipt_changes": {"source_sha": "c" * 40}},
                {"changes": {"REJECT_SIGNATURE": "receipt-signature"}},
                {"changes": {"REJECT_SIGNATURE": "oci-signature"}},
                {"pages": [[dict(tag_name=t, immutable=True, draft=False, prerelease=False,
                                 published_at="fixture") for t in (tag, "assertion-memory-v8.0.0")]]},
                {"pages": [[dict(tag_name=tag, immutable=True, draft=False, prerelease=False,
                                 published_at="fixture")] * 2]},
                {"pages": [[dict(tag_name=tag, immutable=True, draft=False, prerelease=False,
                                 published_at="fixture")], {"unexpected": "not a page"}]},
                {"pages": [[]]},
            ):
                with self.subTest(case=case):
                    refused, events = run(**case)
                    self.assertNotEqual(refused.returncode, 0)
                    self.assertFalse(any(event.startswith("advance ") for event in events))

            for attempt in ("1", "2"):
                ok, events = run(replay=True, changes={"GITHUB_RUN_ATTEMPT": attempt})
                self.assertEqual(ok.returncode, 0, ok.stderr)
                self.assertEqual(events, ["branch", "rules", "receipt-signature", "release-tag", "oci-signature",
                                          "image-metadata", "ancestry",
                                          f"advance base {tag} {source} {image}"])
            for case in (
                {"branch": {}},
                {"branch": {"name":"delivery/portainer/base-test", "protected":False, "commit":{"sha":"9" * 40}}},
                {"branch": {"name":"delivery/portainer/base-prod", "protected":True, "commit":{"sha":"9" * 40}}},
                {"rules": []},
                {"rules": [[{"type":"deletion"}]]},
                {"rules": [[{"type":"non_fast_forward"}]]},
                {"changes": {"REJECT_ANCESTRY": "true"}},
                {"changes": {"GITHUB_RUN_ATTEMPT": "0"}},
                {"changes": {"GITHUB_REPOSITORY": "other/craft"}},
                {"changes": {"GITHUB_REF": "refs/heads/other"}},
                {"changes": {"GITHUB_REF_PROTECTED": "false"}},
                {"changes": {"GITHUB_EVENT_NAME": "pull_request"}},
                {"changes": {"REJECT_SIGNATURE": "receipt-signature"}},
                {"changes": {"REJECT_SIGNATURE": "oci-signature"}},
                {"receipt_changes": {"source_sha": "d" * 40}},
                {"receipt_changes": {"product": "visual"}},
                {"tag_input": "assertion-memory-visual-v7.3.0"},
                {"tag_input": "assertion-memory-v7.2.12"},
                {"immutable": False},
                {"corrupt": True},
            ):
                with self.subTest(replay_case=case):
                    refused, events = run(replay=True, **case)
                    self.assertNotEqual(refused.returncode, 0)
                    self.assertFalse(any(event.startswith("advance ") for event in events))

    def test_dispatch_is_base_test_only_and_exclusive(self):
        repo = Path(__file__).resolve().parents[4]
        flow = (repo / ".github/workflows/release-please.yml").read_text()
        replay = flow.split("  replay_base_test:\n", 1)[1]
        for text in ("github.event_name == 'workflow_dispatch'", "github.ref_protected",
                     "inputs.replay_visual_test_tag == ''", "!inputs.propose_release_prs",
                     "!inputs.probe_coolify", "inputs.resume_product_draft_pr == ''",
                     "inputs.recover_product_before_draft_pr == ''",
                     "inputs.recover_failed_run == ''", "inputs.recover_validator_head == ''",
                     "inputs.recover_source_sha == ''", "inputs.recover_existing_draft_id == ''",
                     "group: craft-base-gitops", "attestations: read",
                     "replay-base-test.sh"):
            self.assertIn(text, replay)
        self.assertNotIn("id-token:", replay)
        self.assertNotIn("PORTAINER_TEST_GITOPS_READY", replay)
        for other in ("discover", "probe_coolify", "admit_visual_test_replay"):
            self.assertIn("inputs.replay_base_test_tag",
                          flow.split(f"\n  {other}:\n", 1)[1].split("    runs-on:", 1)[0])
        prod = (repo / ".github/workflows/base-prod-gitops.yml").read_text()
        self.assertIn("github.event_name == 'workflow_dispatch'", prod)
        self.assertNotIn("workflow_run:", prod)
        self.assertNotIn("replay_base_test", prod)
        classifier = Path(__file__).with_name("qualify_base_test.py").read_text()
        self.assertIn("run.get('event') == 'pull_request'", classifier)

    def test_workflow_admits_native_retry_and_retains_original_dependencies(self):
        here=Path(__file__).resolve().parents[4]
        workflow=(here/'.github/workflows/release-craft-service.yml').read_text()
        gate=workflow.split('  deliver_test_git:',1)[1]
        job_condition=gate.split('    runs-on:',1)[0]
        self.assertIn('needs: [draft, prepare, promote]',job_condition)
        self.assertNotIn("github.run_attempt == '1'",job_condition)
        self.assertNotIn('PORTAINER_TEST_GITOPS_READY',job_condition)
        self.assertIn("github.event.action == 'closed'",job_condition)
        self.assertIn('github.event.pull_request.merge_commit_sha',job_condition)
        self.assertIn("if: inputs.product == 'base'",gate)
        self.assertIn('"$source" == "$GITHUB_SHA" && "$image" == "$IMAGE"',gate)
        self.assertLess(gate.index('admit-base-test.sh'),gate.index('advance.py'))
        self.assertNotIn("PORTAINER_TEST_GITOPS_READY", gate)
