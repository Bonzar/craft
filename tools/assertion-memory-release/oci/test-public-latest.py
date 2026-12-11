"""Exercise the promotion shell with fake GitHub and Docker commands."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

SCRIPT = Path(__file__).with_name("promote-public-latest.sh")
FAKE = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
a = sys.argv[1:]
env = os.environ
if pathlib.Path(sys.argv[0]).name == "gh":
    if a[:2] == ["attestation", "verify"]:
        subject = a[2]
        if (subject.startswith("oci://") and env.get("DENY_IMAGE_SIGNATURE")) or (
                not subject.startswith("oci://") and env.get("DENY_RECEIPT_SIGNATURE")):
            sys.exit(96)
        required = ("prepare-craft-release-image.yml" if subject.startswith("oci://")
                    else "release-craft-service.yml")
        if f"Bonzar/craft/.github/workflows/{required}" not in a or "--source-ref" not in a or (
                "refs/heads/main" not in a or env["SOURCE_SHA"] not in a):
            sys.exit(95)
        sys.exit(0)
    path = next(s for s in a if s.startswith("repos/"))
    response = json.loads(env["RESPONSES"])[path]
    if response is None:
        sys.exit(1)
    if isinstance(response, str):
        print(response)
    else:
        print(json.dumps(response))
elif pathlib.Path(sys.argv[0]).name == "git":
    if a[0] == "fetch":
        pathlib.Path(env["FETCHED_REF"]).write_text(a[-1])
    else:
        ref = pathlib.Path(env["FETCHED_REF"]).read_text()
        print("c" * 40 if ref.endswith(env.get("MOVED_TAG", "never-match")) else "a" * 40)
else:
    if a[0] == "--config":
        a = a[2:]
    if a[0] == "pull":
        sys.exit(1 if a[-1] == env.get("DENIED_IMAGE") else 0)
    if a[0] == "image":
        ref = a[-1]
        print(json.dumps(json.loads(env["INSPECT"])[ref]))
    if a[0] == "login":
        sys.stdin.read()
    if a[:3] == ["buildx", "imagetools", "create"]:
        with open(env["ALIAS_LOG"], "a") as out:
            out.write(a[-2] + " " + a[-1] + "\n")
    if a[:3] == ["buildx", "imagetools", "inspect"]:
        target = a[3]
        records = pathlib.Path(env["ALIAS_LOG"])
        if target.endswith(":2.0.0") and not (
            records.exists() and any(line.startswith(target + " ") for line in records.read_text().splitlines())
        ):
            if target == env.get("VERSION_COLLISION"):
                print(json.dumps({"digest": "sha256:" + "f" * 64}))
                sys.exit(0)
            print("ERROR: " + target + ": not found", file=sys.stderr)
            sys.exit(1)
        prefix = target.rsplit(":", 1)[0]
        ref = next(ref for ref in json.loads(env["INSPECT"]) if ref.startswith(prefix + "@"))
        print(json.dumps({"digest": ref.split("@", 1)[1]}))
'''


class LatestPromotion(unittest.TestCase):
    def test_alias_matrix(self):
        for case in ("complete", "missing-image", "partial-release", "old-tag",
                     "anonymous-denied", "wrong-label", "manual-replay",
                     "wrong-source", "moved-tag", "bad-receipt", "version-collision",
                     "base-only", "visual-only", "visual-fails-base-publishes",
                     "base-fails-visual-publishes", "retry"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                self.check_case(case, Path(directory))

    def test_same_run_retry_promotion(self):
        for case in ("attest-retry-complete", "attest-retry-bad-receipt-signature",
                     "attest-retry-bad-image-signature", "attest-retry-foreign-draft",
                     "attest-retry-bad-checkpoint", "attest-retry-mutable-release"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                self.check_case(case, Path(directory))

    def check_case(self, case, directory):
        for command in ("docker", "gh", "git"):
            executable = directory / command
            executable.write_text(FAKE)
            executable.chmod(0o755)
        alias = directory / "alias"
        env = os.environ | {
            "PATH": f"{directory}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "Bonzar/craft",
            "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "pull_request",
            "GH_TOKEN": "fixture", "GITHUB_ACTOR": "fixture", "ALIAS_LOG": str(alias),
            "GITHUB_RUN_ATTEMPT": "1",
            "FETCHED_REF": str(directory / "fetched-ref"),
        }
        responses, inspect, tags, refs = {}, {}, [], []
        for ident, product, package in ((1, "base", "assertion-memory"), (2, "visual", "assertion-memory-visual")):
            tag, sha = f"{package}-v2.0.0", "a" * 40
            ref = f"ghcr.io/bonzar/{package}@sha256:" + str(ident) * 64
            tags.append(tag)
            refs.append(ref)
            env.update({f"{product.upper()}_TAG": tag, f"{product.upper()}_SHA": sha,
                        f"{product.upper()}_IMAGE": ref})
            receipt = json.dumps(dict(product=product, release_tag=tag, source_sha=sha, image=ref,
                                      image_digest=ref.split("@")[1],
                                      draft_release_id=ident + (10 if case == "attest-retry-foreign-draft" else 0),
                                      repo="Bonzar/craft", anonymous_pull="PASS"))
            responses[f"repos/Bonzar/craft/releases/assets/{ident}"] = receipt
            responses[f"repos/Bonzar/craft/releases/tags/{tag}"] = dict(
                id=ident, immutable=case != "attest-retry-mutable-release",
                draft=False, prerelease=False, tag_name=tag, target_commitish=sha, published_at="fixture",
                assets=[dict(name="craft-oci-receipt.json", state="uploaded", id=ident,
                             digest="sha256:" + hashlib.sha256((receipt + "\n").encode()).hexdigest())],
            )
            inspect[ref] = [dict(Architecture="amd64", Os="linux", RepoDigests=[ref],
                                 Config={"Labels": {"org.opencontainers.image.revision": sha,
                                                    "org.opencontainers.image.version": tag}})]
        if case == "wrong-source":
            responses[f"repos/Bonzar/craft/releases/tags/{tags[0]}"]["target_commitish"] = "b" * 40
        if case == "moved-tag":
            env["MOVED_TAG"] = tags[0]
        if case == "bad-receipt":
            responses["repos/Bonzar/craft/releases/assets/1"] += " "
        if case == "partial-release":
            responses[f"repos/Bonzar/craft/releases/tags/{tags[0]}"]["draft"] = True
        if case == "old-tag":
            tags.extend(("assertion-memory-v3.0.0", "assertion-memory-visual-v3.0.0"))
        if case == "anonymous-denied":
            env["DENIED_IMAGE"] = refs[0]
        if case == "missing-image":
            env["BASE_IMAGE"] = ""
        if case == "wrong-label":
            inspect[refs[0]][0]["Config"]["Labels"]["org.opencontainers.image.version"] = "wrong"
        if case == "version-collision":
            env["VERSION_COLLISION"] = refs[0].split("@")[0] + ":2.0.0"
        if case == "manual-replay":
            env["GITHUB_EVENT_NAME"] = "workflow_dispatch"
        responses["repos/Bonzar/craft/releases?per_page=100"] = "\n".join(tags)
        env.update(RESPONSES=json.dumps(responses), INSPECT=json.dumps(inspect))
        product = "visual" if case in ("visual-only", "base-fails-visual-publishes") else "base"
        other = 0 if product == "visual" else 1
        result_image = env[product.upper() + "_IMAGE"]
        if case.endswith("-only"):
            responses.pop(f"repos/Bonzar/craft/releases/tags/{tags[other]}")
            inspect.pop(refs[other])
        if "-fails-" in case:
            responses[f"repos/Bonzar/craft/releases/tags/{tags[other]}"] = None
            inspect.pop(refs[other])
        if case == "retry":
            env["GITHUB_RUN_ATTEMPT"] = "2"
        if case.startswith("attest-retry-"):
            prefix = "service (base, assertion-memory, prototypes/assertion_memory) / prepare / "
            def job(name, verdict, details):
                return dict(name=prefix+name, run_id=17, status="completed", conclusion=verdict,
                            steps=[dict(name=step, status="completed", conclusion=state)
                                   for step, state in details])
            jobs = [
                job("verify_draft", "success", [("Recheck the exact draft before publishing", "success")]),
                job("publish", "success", [("Publish only the already verified image", "success")]),
                job("admit_attestation", "success", [
                    ("Revalidate the exact unpublished draft for this attempt", "success")]),
                job("attest", "failure", [
                    ("Verify current draft admission and exact immutable image", "success"),
                    ("Attest the published immutable image through GitHub", "failure")])]
            responses["repos/Bonzar/craft/actions/runs/17/attempts/1/jobs?per_page=100"] = dict(
                total_count=len(jobs), jobs=jobs)
            product_tag=env["BASE_TAG"]
            source=env["BASE_SHA"]
            checkpoint=dict(product="base", repo="Bonzar/craft", source=source, workflow_sha=source,
                            workflow=".github/workflows/prepare-craft-release-image.yml", tag=product_tag,
                            image=result_image, staged=f"{result_image.split('@')[0]}:{product_tag}-17",
                            payload="3"*64, transfer="4"*64,
                            run=18 if case == "attest-retry-bad-checkpoint" else 17,
                            draft=1, epoch=int(time.time()))
            env.update(GITHUB_RUN_ATTEMPT="2", GITHUB_RUN_ID="17", GITHUB_SHA=source,
                       GITHUB_REF_PROTECTED="true", DRAFT_RELEASE_ID="1",
                       PUSH_CHECKPOINT=json.dumps(checkpoint))
            if case == "attest-retry-bad-receipt-signature":
                env["DENY_RECEIPT_SIGNATURE"]="true"
            if case == "attest-retry-bad-image-signature":
                env["DENY_IMAGE_SIGNATURE"]="true"
        env.update(RESPONSES=json.dumps(responses), INSPECT=json.dumps(inspect),
                   PRODUCT=product, IMAGE=result_image,
                   RELEASE_TAG=env[product.upper()+"_TAG"], SOURCE_SHA=env[product.upper()+"_SHA"])
        result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
        if case in ("complete", "base-only", "visual-only", "visual-fails-base-publishes",
                    "base-fails-visual-publishes", "attest-retry-complete"):
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(alias.read_text().splitlines(), [
                f"{result_image.split('@')[0]}:{tag} {result_image}" for tag in ("2.0.0", "latest")
            ])
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(alias.exists())


if __name__ == "__main__":
    unittest.main()
