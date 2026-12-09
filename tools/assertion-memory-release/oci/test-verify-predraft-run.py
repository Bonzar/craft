import copy
import importlib.util
import unittest
from pathlib import Path
spec = importlib.util.spec_from_file_location("guard", Path(__file__).with_name("verify-predraft-run.py"))
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

R = guard.REPO
S, H = "a" * 40, "b" * 40
C = "assertion-memory"
B = "release-please--branches--main--components--" + C
PR = dict(number=615, state="closed", merged=True, merged_at="2026-12-09T15:09:28Z",
          user={"login":"bonzar-craft-release[bot]"}, base={"ref":"main","repo":{"full_name":R}},
          head={"ref":B,"repo":{"full_name":R},"sha":H}, merge_commit_sha=S,
          title="chore(main): release assertion-memory 9.2.7", labels=[{"name":"autorelease: pending"}])
RUN = dict(id=9,event="pull_request",path=guard.TOP,run_attempt=1,status="completed",conclusion="failure",
           repository={"full_name":R},head_repository={"full_name":R},head_sha=H,head_branch=B,
           run_started_at="2026-12-09T15:09:32Z",pull_requests=[],
           referenced_workflows=[{"sha":S,"ref":"refs/heads/main","path":f"{guard.REUSABLE}@{S}"}])
JOBS = [dict(name="service (base, assertion-memory, prototypes/assertion_memory) / draft",
             status="completed",conclusion="failure",steps=[
                 {"name": n, "conclusion": c} for n,c in
                 [(guard.GATE,"failure"),(guard.CREATOR,"skipped"),(guard.RESUME,"skipped")]])]


class Evidence(unittest.TestCase):
    def check(self, pr=PR, run=RUN, jobs=JOBS):
        return guard.verify_failed_closure(pr,run,jobs,number=615,run_id=9,source=S,head=H,
                                           product="base",component=C,source_path="prototypes/assertion_memory")

    def test_positive_without_pull_requests(self):
        self.assertTrue(self.check())

    def test_missing_source_is_not_positive(self):
        with self.assertRaises(ValueError):
            self.check(run={**RUN, "referenced_workflows":[]})

    def test_mismatched_source_head_status_or_timing(self):
        for changes in [
            {"head_sha":"c"*40},{"run_attempt":2},{"conclusion":"success"},
            {"run_started_at":"2026-12-09T15:09:27Z"},{"pull_requests":[{"number":616}]},
            {"referenced_workflows":[{**RUN["referenced_workflows"][0],"ref":"refs/heads/other"}]},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.check(run={**RUN,**changes})
        with self.assertRaises(ValueError):
            self.check(pr={**PR,"labels":[{"name":"autorelease: tagged"}]})

    def test_writer_already_ran_or_wrong_job(self):
        jobs = copy.deepcopy(JOBS)
        jobs[0]["steps"][1]["conclusion"] = "success"
        with self.assertRaises(ValueError):
            self.check(jobs=jobs)
        with self.assertRaises(ValueError):
            self.check(jobs=[{**JOBS[0],"name":"service (visual) / draft"}])



class DraftWrite(unittest.TestCase):
    def invoke(self, *, ref="404", duplicate=False, stale=False, extra_file=False, post_error=False, reuse="", invalid_draft=False, attached=False):
        import json
        import os
        import subprocess
        import tempfile
        here = Path(__file__).resolve().parent
        version = "9.2.7"
        manifest = ".github/release-services/base/manifest.json"
        notes = "prototypes/assertion_memory/CHANGELOG.md"
        tag = "assertion-memory-v" + version
        with tempfile.TemporaryDirectory() as d:
            temp = Path(d)
            pr = {**PR, "body": "Reviewed release notes"}
            (temp / "pr").write_text(json.dumps(pr))
            (temp / "run").write_text(json.dumps(RUN))
            (temp / "jobs").write_text(json.dumps([{"jobs": JOBS}]))
            files = [dict(filename=name, status="modified") for name in (manifest, notes)]
            if extra_file:
                files.append(dict(filename="unexpected.py", status="added"))
            (temp / "files").write_text(json.dumps(files))
            entry = {"tag_name": tag, "id": 123, "draft": True}
            (temp / "releases").write_text(json.dumps([[entry]] if duplicate or reuse else [[]]))
            draft = dict(id=123, tag_name=tag, target_commitish=S, draft=True, prerelease=False, published_at=None, assets=[])
            draft["author"] = {"login":"other" if invalid_draft else "github-actions[bot]"}
            draft["body"] = f"<!-- craft-release-recovery-v1 pr=615 head={H} source={S} run=9 -->"
            if attached:
                draft["assets"] = [{"name":"craft-oci-receipt.json"}]
            (temp / "draft").write_text(json.dumps(draft))
            gh = temp / "gh"
            gh.write_text("""#!/bin/bash
set -eu
for arg in "$@"; do
  case "$arg" in
    */git/ref/tags/*)
      printf 'HTTP/2 %s\\n' "$FAKE_REF"; [[ "$FAKE_REF" == 200 ]]; exit ;;
    */pulls/615/files*) exec cat "$FAKE_DIR/files" ;;
    */pulls/615) exec cat "$FAKE_DIR/pr" ;;
    */actions/runs/9/attempts/1/jobs*) exec cat "$FAKE_DIR/jobs" ;;
    */actions/runs/9) exec cat "$FAKE_DIR/run" ;;
    */releases\\?*) exec cat "$FAKE_DIR/releases" ;;
    */releases/123) exec cat "$FAKE_DIR/draft" ;;
    */releases)
      [[ "$*" == *'--method POST'* && "$*" == *'--input '* ]]
      cp "$6" "$FAKE_DIR/request"
      [[ "$FAKE_POST_ERROR" == 0 ]] || exit 1
      exec cat "$FAKE_DIR/draft"
      ;;
  esac
done
exit 99
""")
            gh.chmod(0o700)
            git = temp / "git"
            git.write_text("""#!/bin/bash
set -eu
if [[ "$1" == merge-base ]]; then exit 0; fi
[[ "$1" == show ]]
if [[ "$2" != "$SOURCE_SHA:"* && "$FAKE_STALE" == 1 ]]; then version=9.2.8; else version=9.2.7; fi
printf '{"prototypes/assertion_memory":"%s"}\\n' "$version"
""")
            git.chmod(0o700)
            summary, output = temp / "summary", temp / "output"
            env = {**os.environ, "PATH": f"{temp}:{os.environ['PATH']}", "FAKE_DIR":d, "FAKE_REF":ref,
                   "FAKE_STALE":str(int(stale)), "FAKE_POST_ERROR":str(int(post_error)),
                   "GITHUB_REPOSITORY":R,"GITHUB_REF":"refs/heads/main","GITHUB_REF_PROTECTED":"true",
                   "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1","GITHUB_WORKSPACE":str(here.parents[2]),
                   "GITHUB_SHA":"c"*40,"GITHUB_ACTOR":"operator","GITHUB_STEP_SUMMARY":str(summary),
                   "GITHUB_OUTPUT":str(output),"PR_NUMBER":"615","FAILED_RUN":"9","EXPECTED_HEAD":H,
                   "SOURCE_SHA":S,"EXISTING_DRAFT_ID":reuse,"PRODUCT":"base","COMPONENT":C,"SOURCE_PATH":"prototypes/assertion_memory"}
            result = subprocess.run(["bash", str(here / "recover-product-before-draft.sh")],
                                    env=env, capture_output=True, text=True)
            request = temp / "request"
            return (result, json.loads(request.read_text()) if request.exists() else None,
                    output.read_text() if output.exists() else "")

    def test_exact_draft_not_publish(self):
        result, payload, output = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(payload["target_commitish"], S)
        self.assertEqual(payload["tag_name"], "assertion-memory-v9.2.7")
        self.assertIs(payload["draft"], True)
        self.assertEqual(payload["make_latest"], "false")
        self.assertIn("id=123", output)

    def test_no_write_on_tag_draft_auth_source_or_extra_diff(self):
        for args in ({"ref":"200"}, {"ref":"403"}, {"ref":"500"}, {"duplicate":True},
                     {"stale":True}, {"extra_file":True}):
            with self.subTest(args=args):
                result, request, output = self.invoke(**args)
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIsNone(request)
                self.assertEqual(output, "")

    def test_explicit_reuse_never_posts(self):
        result, request, output = self.invoke(reuse="123")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(request)
        self.assertIn("id=123", output)
        for args in ({"reuse":"124"}, {"reuse":"123", "invalid_draft":True},
                     {"reuse":"123", "attached":True}):
            with self.subTest(args=args):
                result, request, output = self.invoke(**args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(request)
                self.assertEqual(output, "")

    def test_uncertain_post_emits_no_build_outputs(self):
        result, request, output = self.invoke(post_error=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNotNone(request)
        self.assertEqual(output, "")


class Reconcile(unittest.TestCase):
    def invoke(self, *, immutable=True, trusted=True, labels=("autorelease: pending",), exit_on_remove=False):
        import hashlib
        import json
        import os
        import subprocess
        import tempfile
        here = Path(__file__).resolve().parent
        tag = "assertion-memory-v9.2.7"
        with tempfile.TemporaryDirectory() as d:
            temp = Path(d)
            records = {
                "pr": {**PR,"labels":[{"name":x} for x in labels]},
                "run": RUN, "jobs":[{"jobs":JOBS}],
                "receipt": dict(schema_version=1,repo=R,product="base",draft_release_id=123,
                                release_tag=tag,source_sha=S,anonymous_pull="PASS",
                                image_digest="sha256:"+"1"*64,image="ghcr.io/bonzar/base@sha256:"+"1"*64)
            }
            receipt = json.dumps(records["receipt"]).encode()
            records["release"] = dict(
                id=123,immutable=immutable,draft=False,prerelease=False,published_at="now",
                tag_name=tag,target_commitish=S,author={"login":"github-actions[bot]"},
                body=f"<!-- craft-release-recovery-v1 pr=615 head={H} source={S} run=9 -->",
                assets=[dict(id=9,name="craft-oci-receipt.json",state="uploaded",
                             digest="sha256:"+hashlib.sha256(receipt).hexdigest())])
            for name,value in records.items():
                (temp / name).write_text(json.dumps(value))
            (temp / "git").write_text("""#!/bin/bash
case "$1" in
  merge-base|fetch) exit 0;;
  rev-parse) printf '%s\\n' "$SOURCE_SHA";;
  *) exit 99;;
esac
""")
            (temp / "gh").write_text("""#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
d=Path(os.environ["FAKE_DIR"]); args=sys.argv[1:]
if args[:2]==["attestation","verify"]:
    assert "--signer-digest" in args and "--deny-self-hosted-runners" in args
    sys.exit(0 if os.environ["FAKE_TRUSTED"]=="1" else 1)
for prefix,name in [("/pulls/615","pr"),("/actions/runs/9/attempts/1/jobs?per_page=100","jobs"),
                    ("/actions/runs/9","run"),("/releases/tags/assertion-memory-v9.2.7","release"),
                    ("/releases/assets/9","receipt")]:
    if any(a.endswith(prefix) for a in args):
        sys.stdout.write((d/name).read_text());sys.exit(0)
if args[:3] in (["api","--method","POST"],["api","--method","DELETE"]):
    proof=json.loads((d/"pr").read_text())
    if args[2]=="POST":
        assert args[3].endswith("/issues/615/labels") and "labels[]=autorelease: tagged" in args
        proof["labels"].append({"name":"autorelease: tagged"})
    else:
        assert args[3].endswith("/issues/615/labels/autorelease%3A%20pending")
        if os.environ["FAKE_REMOVE_FAIL"]=="1":sys.exit(1)
        proof["labels"]=[i for i in proof["labels"] if i["name"]!="autorelease: pending"]
    (d/"pr").write_text(json.dumps(proof))
    with (d/"writes").open("a") as f:f.write(args[2]+'\\n')
    sys.exit(0)
sys.exit(99)
""")
            for binary in ("gh","git"):
                (temp/binary).chmod(0o700)
            env = {**os.environ,"PATH":f"{temp}:{os.environ['PATH']}","FAKE_DIR":d,"FAKE_TRUSTED":str(int(trusted)),
                   "FAKE_REMOVE_FAIL":str(int(exit_on_remove)),"GITHUB_REPOSITORY":R,"GITHUB_REF":"refs/heads/main",
                   "GITHUB_REF_PROTECTED":"true","GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_WORKSPACE":str(here.parents[2]),
                   "GITHUB_SHA":"c"*40,"GITHUB_STEP_SUMMARY":str(temp/"summary"),"PR_NUMBER":"615","FAILED_RUN":"9",
                   "EXPECTED_HEAD":H,"SOURCE_SHA":S,"DRAFT_RELEASE_ID":"123","RELEASE_TAG":tag,"PRODUCT":"base",
                   "COMPONENT":C,"SOURCE_PATH":"prototypes/assertion_memory"}
            result=subprocess.run(["bash",str(here/"reconcile-recovered-product.sh")],env=env,capture_output=True,text=True)
            writes=(temp/"writes").read_text().splitlines() if (temp/"writes").exists() else []
            return result,writes

    def test_transition_after_immutable_attestation_and_readback(self):
        result,writes=self.invoke()
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(writes,["POST","DELETE"])

    def test_reconciliation_is_idempotent_from_both_partial_states(self):
        result,writes=self.invoke(labels=("autorelease: tagged","autorelease: pending"))
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(writes,["DELETE"])
        result,writes=self.invoke(labels=("autorelease: tagged",))
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(writes,[])
        result,writes=self.invoke(exit_on_remove=True)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(writes,["POST"])

    def test_untrusted_or_mutable_is_never_marked_tagged(self):
        for changes in ({"immutable":False},{"trusted":False}):
            with self.subTest(changes=changes):
                result,writes=self.invoke(**changes)
                self.assertNotEqual(result.returncode,0)
                self.assertEqual(writes,[])

if __name__ == "__main__":
    unittest.main()
