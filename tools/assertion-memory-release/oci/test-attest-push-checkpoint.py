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

    def test_retry_proves_only_exact_first_failed_attest_step(self):
        prefix = "service (base, assertion-memory, prototypes/assertion_memory) / prepare / "
        first = dict(name=prefix+"publish",run_id=17,status="completed",conclusion="success")
        second = dict(name=prefix+"attest",run_id=17,status="completed",conclusion="failure",steps=[
            dict(name="Attest the published immutable image through GitHub",conclusion="failure")])
        job_history("base",17,get=lambda:dict(jobs=[first,second],total_count=2))
        for a,b,n in ((first|{"conclusion":"failure"},second,2),
                      (first,second|{"run_id":18},2), (first,second|{"steps":[]},2),
                      (first,second|{"conclusion":"success"},2), (first,second,3)):
            with self.subTest(a=a,b=b,n=n), self.assertRaises(ValueError):
                job_history("base",17,get=lambda:dict(jobs=[a,b],total_count=n))

    @unittest.skipUnless(shutil.which("jq"), "release runner needs jq")
    def test_exact_retry_shell_never_signs_sealed_or_unreadable_draft(self):
        repo = HERE.parents[2]
        workflow=(repo/".github/workflows/prepare-craft-release-image.yml").read_text()
        shell=workflow.split('      - name: Check original push checkpoint and exact open draft',1)[1]
        shell=shell.split('        run: |\n',1)[1].split('      - name:',1)[0]
        shell="\n".join(line[10:] for line in shell.splitlines())
        prefix = "service (base, assertion-memory, prototypes/assertion_memory) / prepare / "
        jobs=[dict(name=prefix+"publish",run_id=17,status="completed",conclusion="success"),
              dict(name=prefix+"attest",run_id=17,status="completed",conclusion="failure",steps=[
                  dict(name="Attest the published immutable image through GitHub",conclusion="failure")])]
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
                q=subprocess.run(["bash","-c",shell],cwd=repo,env=var,capture_output=True)
                self.assertEqual(q.returncode==0,admitted,q.stderr)
                self.assertEqual((fixture/"trace").read_text()=="digest-read\n",admitted)

    def test_yaml_phase_scopes_are_separate_and_trust_stays_at_existing_finalize(self):
        repo = HERE.parents[2]
        workflow=(repo/".github/workflows/prepare-craft-release-image.yml").read_text()
        push,sign=workflow.split("  publish:\n",1)[1].split("  attest:\n",1)
        self.assertIn("github.run_attempt == 1", push)
        self.assertIn("docker push",push)
        self.assertNotIn("actions/attest@",push)
        self.assertNotIn("packages: write",sign)
        self.assertNotIn("docker push",sign)
        self.assertNotIn("download-artifact@",sign)
        self.assertLess(sign.index("require-draft.sh"),sign.index("actions/attest@"))
        self.assertIn("github.run_attempt == 2",sign)
        service=(repo/".github/workflows/release-craft-service.yml").read_text()
        self.assertIn("--signer-workflow Bonzar/craft/.github/workflows/prepare-craft-release-image.yml",service)
        self.assertIn('--signer-digest "$GITHUB_SHA" --source-ref refs/heads/main --deny-self-hosted-runners', service)


if __name__=="__main__":
    unittest.main()
