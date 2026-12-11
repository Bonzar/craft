import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
import runpy
import unittest

HERE = Path(__file__).resolve().parent
M = runpy.run_path(str(HERE / "attest-push-checkpoint.py"))
validate, job_history = M["validate"], M["job_history"]


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.digest = "sha256:" + "d"*64
        self.name = "ghcr.io/bonzar/assertion-memory"
        self.image = self.name + "@" + self.digest
        self.source = "a"*40
        self.tag = "assertion-memory-v9.2.13"
        self.evidence = dict(product="base",repo="Bonzar/craft",workflow=M["WORKFLOW"],
                             source=self.source,workflow_sha=self.source,tag=self.tag,image=self.image,
                             staged=self.name+":"+self.tag+"-17",run=17,draft=71,epoch=555,
                             payload="b"*64,transfer="c"*64)
        self.env = dict(PRODUCT="base",SOURCE_SHA=self.source,RELEASE_TAG=self.tag,
                        GITHUB_RUN_ATTEMPT="1",GITHUB_REPOSITORY="Bonzar/craft",
                        GITHUB_REF="refs/heads/main",GITHUB_REF_PROTECTED="true",
                        GITHUB_EVENT_NAME="pull_request",GITHUB_SHA=self.source,
                        GITHUB_RUN_ID="17",DRAFT_RELEASE_ID="71",IMAGE=self.image)

    def run_checkpoint(self, *, env=None, evidence=None, now=556, history=None):
        checks = [] if history is None else history
        var = self.env | {"PUSH_CHECKPOINT":json.dumps(self.evidence | (evidence or {}))} | (env or {})
        return validate(var, now=now, retry=lambda product,run: checks.append((product,run)))

    def test_first_attempt_and_one_bounded_retry_have_identical_subject(self):
        checks = []
        self.assertEqual(self.run_checkpoint(), (self.name,self.digest))
        self.assertEqual(self.run_checkpoint(env={"GITHUB_RUN_ATTEMPT":"2"},history=checks),
                         (self.name,self.digest))
        self.assertEqual(checks,[("base",17)])
        with self.assertRaises(ValueError):
            self.run_checkpoint(env={"GITHUB_RUN_ATTEMPT":"3"})

    def test_foreign_checkpoint_and_excess_age_refuse(self):
        for e in ({"source":"e"*40},{"workflow_sha":"f"*40},{"draft":72},{"run":18},
                  {"staged":self.name+":latest"},{"workflow":"other.yml"},{"repo":"elsewhere/craft"},
                  {"epoch":557},{"epoch":False},{"transfer":"bad"},{"product":"visual"}):
            with self.subTest(e=e), self.assertRaises(ValueError):
                self.run_checkpoint(evidence=e)
        with self.assertRaises(ValueError):
            self.run_checkpoint(now=self.evidence["epoch"]+86401)
        with self.assertRaises(ValueError):
            self.run_checkpoint(env={"IMAGE":self.name+"@extra@"+self.digest})
        with self.assertRaises(ValueError):
            self.run_checkpoint(env={"GITHUB_REF_PROTECTED":"false"})
        with self.assertRaises(ValueError):
            self.run_checkpoint(env={"GITHUB_RUN_ATTEMPT":"2","GITHUB_SHA":"e"*40},
                                evidence={"workflow_sha":"e"*40})

    def history_jobs(self):
        prefix = "service (base, assertion-memory, prototypes/assertion_memory) / prepare / "
        def job(name, conclusion, steps):
            return dict(name=prefix+name, run_id=17, status="completed", conclusion=conclusion,
                        steps=[dict(name=label, status="completed", conclusion=result)
                               for label, result in steps])
        return [
            job("verify_draft", "success", [("Recheck the exact draft before publishing", "success")]),
            job("publish", "success", [("Publish only the already verified image", "success")]),
            job("admit_attestation", "success", [("Revalidate the exact unpublished draft for this attempt", "success")]),
            job("attest", "failure", [("Verify current draft admission and exact immutable image", "success"),
                                     ("Attest the published immutable image through GitHub", "failure")]),
        ]

    def test_retry_proves_only_exact_first_failed_attest_step(self):
        original = self.history_jobs()
        job_history("base",17,get=lambda:dict(jobs=original,total_count=4))
        for index, changes in (
                (0, {"conclusion": "failure"}),
                (1, {"conclusion": "failure"}),
                (1, {"steps": []}),
                (2, {"conclusion": "failure"}),
                (3, {"run_id":18}),
                (3, {"steps": []}),
                (3, {"conclusion":"success"}),
                (3, {"steps":[original[3]["steps"][0] | {"status":"in_progress"}, original[3]["steps"][1]]}),
                (3, {"steps":[original[3]["steps"][0] | {"conclusion":"failure"}, original[3]["steps"][1]]}),
                (3, {"steps": original[3]["steps"] + [original[3]["steps"][1]]}),
        ):
            jobs = original[:]
            jobs[index] = jobs[index] | changes
            with self.subTest(index=index,changes=changes), self.assertRaises(ValueError):
                job_history("base",17,get=lambda:dict(jobs=jobs,total_count=len(jobs)))
        for jobs, count in ((original,5),(original[1:],3),(original + [original[0]],5)):
            with self.subTest(count=count), self.assertRaises(ValueError):
                job_history("base",17,get=lambda:dict(jobs=jobs,total_count=count))

    def workflow_shell(self, name):
        from itertools import takewhile
        workflow=(HERE.parents[2]/".github/workflows/prepare-craft-release-image.yml").read_text()
        section=workflow.split("      - name: "+name,1)[1].split("        run: |\n",1)[1]
        return "\n".join(line[10:] for line in takewhile(
            lambda line: not line or line.startswith("          "), section.splitlines()))

    @unittest.skipUnless(shutil.which("jq") and shutil.which("sha256sum"), "release runner needs jq and sha256sum")
    def test_push_checkpoint_needs_unique_fresh_registry_digest(self):
        import hashlib
        stage=self.evidence["staged"]
        repo=HERE.parents[2]
        shell=self.workflow_shell("Publish only the already verified image")
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)
            carried=f/"craft-verified-image"
            carried.mkdir()
            payload=b"dummy saved-image archive consumed only by fake Docker"
            (carried/"image.tar.gz").write_bytes(payload)
            fake=f/"docker"
            fake.write_text("""#!/usr/bin/env python3
import json, os, sys
env = os.environ
a = sys.argv[1:]
if a[:1] in (["load"], ["login"]):
    sys.stdin.read()
elif a[:1] == ["push"]:
    if a[1:] != [env["IMAGE_TAG"]] or env["STATE"] == "push-failure":
        sys.exit(3)
elif a[:2] == ["image","inspect"]:
    if len(a) == 3:
        pins = [env["IMAGE"]]
        if env["STATE"] == "ambiguous":
            pins.append(env["IMAGE"].split("@")[0]+"@sha256:"+"f"*64)
        print(json.dumps([dict(RepoDigests=pins)]))
    elif "image.revision" in a[3]:
        print(env["SOURCE_SHA"])
    elif "image.version" in a[3]:
        print(env["RELEASE_TAG"])
    elif "payload.sha256" in a[3]:
        print(env["PAYLOAD_SHA256"])
    else:
        sys.exit(4)
elif a[:3] == ["buildx","imagetools","inspect"]:
    if a[3:] == [env["IMAGE_TAG"], "--format", "{{json .Manifest}}"]:
        digest=env["IMAGE"].split("@")[1]
        if env["STATE"] == "stale-local":
            digest="sha256:"+"e"*64
        print(json.dumps(dict(digest=digest)))
    elif a[3:] != [env["IMAGE"]] or env["STATE"] == "immutable-unavailable":
        sys.exit(5)
else:
    sys.exit(6)
""")
            fake.chmod(0o700)
            out, summary=f/"output",f/"summary"
            for state in ("good","push-failure","ambiguous","stale-local","immutable-unavailable"):
                out.write_text("")
                summary.write_text("")
                env=self.env | dict(STATE=state,IMAGE_TAG=stage,RUNNER_TEMP=str(f),
                    GITHUB_OUTPUT=str(out),GITHUB_STEP_SUMMARY=str(summary),GHCR_TOKEN="fixture",
                    GITHUB_ACTOR="fixture",TRANSFER_SHA256=hashlib.sha256(payload).hexdigest(),
                    PAYLOAD_SHA256="b"*64,PATH=str(f)+os.pathsep+os.environ["PATH"])
                result=subprocess.run(["bash","-c",shell],cwd=repo,env=env,capture_output=True)
                with self.subTest(state=state):
                    self.assertEqual(result.returncode==0,state=="good",result.stderr)
                    checkpoint=[line.split("=",1)[1] for line in out.read_text().splitlines()
                                if line.startswith("checkpoint=")]
                    self.assertEqual(len(checkpoint),int(state=="good"))
                    if checkpoint:
                        expected=dict(env,PUSH_CHECKPOINT=checkpoint[0])
                        self.assertEqual(validate(expected,now=int(time.time())),(self.name,self.digest))

    @unittest.skipUnless(shutil.which("jq"), "release runner needs jq")
    def test_exact_retry_shell_never_signs_sealed_or_unreadable_draft(self):
        repo = HERE.parents[2]
        owner=self.workflow_shell("Revalidate the exact unpublished draft for this attempt")
        signer=self.workflow_shell("Verify current draft admission and exact immutable image")
        jobs=self.history_jobs()
        with tempfile.TemporaryDirectory() as td:
            fixture=Path(td)
            (fixture/"jobs").write_text(json.dumps(dict(total_count=len(jobs),jobs=jobs)))
            for name, body in {
                "gh": """#!/bin/bash
set -eu
case "$*" in
  "api repos/Bonzar/craft/actions/runs/17/attempts/1/jobs?per_page=100") cat "$FIXTURE/jobs" ;;
  "api repos/Bonzar/craft/releases/71") [[ "$RELEASE_QUERY" == ok ]] && cat "$FIXTURE/draft" ;;
  "api --include repos/Bonzar/craft/git/ref/tags/assertion-memory-v9.2.13")
     printf "%s\\n" "HTTP/2 $TAG_STATUS"; [[ "$TAG_STATUS" == 200 ]] ;;
  *) exit 96 ;;
esac
""",
                "docker": """#!/bin/bash
set -eu
[[ "$*" == "buildx imagetools inspect $IMAGE" ]]
echo digest-read >> "$FIXTURE/trace"
""",
            }.items():
                tool=fixture/name
                tool.write_text(body)
                tool.chmod(0o700)
            draft=dict(id=71,tag_name=self.tag,target_commitish=self.source,draft=True,
                       prerelease=False,published_at=None,assets=[])
            for changes, status, query, admitted in (
                ({}, "404", "ok", True),
                ({"id":99}, "404", "ok", False),
                ({"target_commitish":"f"*40}, "404", "ok", False),
                ({"draft":False,"published_at":"old"}, "404", "ok", False),
                ({"assets":[{"name":"craft-oci-receipt.json"}]}, "404", "ok", False),
                ({}, "200", "ok", False),
                ({}, "403", "ok", False),
                ({}, "404", "denied", False),
            ):
                (fixture/"draft").write_text(json.dumps(draft | changes))
                (fixture/"trace").write_text("")
                out=fixture/"output"
                out.write_text("")
                epoch=time.time_ns()//10**9
                var=self.env | dict(GITHUB_RUN_ATTEMPT="2", FIXTURE=str(fixture),
                      TAG_STATUS=status, RELEASE_QUERY=query, GITHUB_OUTPUT=str(out),
                      PATH=str(fixture)+os.pathsep+os.environ["PATH"],
                      PUSH_CHECKPOINT=json.dumps(self.evidence | {"epoch":epoch}))
                q=subprocess.run(["bash","-c",owner],cwd=repo,env=var,capture_output=True)
                self.assertEqual(q.returncode==0,admitted,q.stderr)
                self.assertEqual((fixture/"trace").read_text(),"")
                ticket=out.read_text().strip().removeprefix("owner_ticket=")
                self.assertEqual(bool(ticket),admitted)
                stale=M["owner_ticket"](var | {"GITHUB_RUN_ATTEMPT":"1"})
                for supplied, signs in ((stale,False),(ticket,admitted)):
                    out.write_text("")
                    q=subprocess.run(["bash","-c",signer],cwd=repo,
                                     env=var | {"OWNER_TICKET":supplied},capture_output=True)
                    self.assertEqual(q.returncode==0,signs,q.stderr)
                    self.assertEqual((fixture/"trace").read_text()=="digest-read\n",signs)
                    self.assertEqual(bool(out.read_text()),signs)

    def test_yaml_phase_scopes_are_separate_and_trust_stays_at_existing_finalize(self):
        repo = HERE.parents[2]
        workflow=(repo/".github/workflows/prepare-craft-release-image.yml").read_text()
        push,owner=workflow.split("  publish:\n",1)[1].split("  admit_attestation:\n",1)
        owner,sign=owner.split("  attest:\n",1)
        self.assertIn("    needs: publish", owner)
        self.assertIn("      contents: write", owner)
        self.assertNotIn("packages: ", owner)
        self.assertNotIn("id-token:", owner)
        self.assertNotIn("attestations:", owner)
        self.assertIn("bash \"$d/require-draft.sh\"", owner)
        self.assertNotIn("require-draft.sh",sign)
        self.assertIn("    needs: [publish, admit_attestation]",sign)
        self.assertIn("github.run_attempt == 1", push)
        self.assertIn("docker push",push)
        self.assertLess(push.index('imagetools inspect "$IMAGE_TAG"'),push.index('checkpoint=$(jq'))
        self.assertIn('[[ "$remote" == "$digest" ]] || exit 1',push)
        self.assertNotIn("actions/attest@",push)
        self.assertNotIn("packages: write",sign)
        self.assertNotIn("docker push",sign)
        self.assertNotIn("download-artifact@",sign)
        self.assertLess(sign.index("OWNER_TICKET:"),sign.index("actions/attest@"))
        self.assertIn("github.run_attempt == 2",sign)
        self.assertIn("if: success() && github.run_attempt == 2 && steps.attest.outputs.attestation-url != ''",sign)
        self.assertNotIn('contents: write',sign)
        service=(repo/".github/workflows/release-craft-service.yml").read_text()
        self.assertIn("--signer-workflow Bonzar/craft/.github/workflows/prepare-craft-release-image.yml",service)
        self.assertIn('--signer-digest "$GITHUB_SHA" --source-ref refs/heads/main --deny-self-hosted-runners', service)


if __name__=="__main__":
    unittest.main()
