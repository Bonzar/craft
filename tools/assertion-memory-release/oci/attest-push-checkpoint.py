"""Validate only this protected run's successful OCI publication checkpoint."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

ROOT = "Bonzar/craft"
WORKFLOW = ".github/workflows/prepare-craft-release-image.yml"
SHA = r"[a-f0-9]{40}"
DIGEST = r"sha256:[a-f0-9]{64}"
NONCE = r"[1-9][0-9]{0,15}"
PACKAGE = {"base": ("assertion-memory", "prototypes/assertion_memory"),
           "visual": ("assertion-memory-visual", "tools/assertion-memory-visual")}
MAX_AGE = 86400
ORIGINAL = {
    "verify_draft": ("success", {"Recheck the exact draft before publishing": "success"}),
    "publish": ("success", {"Publish only the already verified image": "success"}),
    "admit_attestation": ("success", {"Revalidate the exact unpublished draft for this attempt": "success"}),
    "attest": ("failure", {
        "Verify current draft admission and exact immutable image": "success",
        "Attest the published immutable image through GitHub": "failure",
    }),
}


def demand(value):
    if not value:
        raise ValueError("attestation checkpoint refused")


def unique(pairs):
    fields = dict(pairs)
    demand(len(fields) == len(pairs))
    return fields


def job_history(product, run, get=None):
    package, path = PACKAGE[product]
    prefix = f"service ({product}, {package}, {path}) / prepare / "
    if get is None:
        get = lambda: json.loads(subprocess.check_output(["gh", "api",
            f"repos/{ROOT}/actions/runs/{run}/attempts/1/jobs?per_page=100"], timeout=30),
                                 object_pairs_hook=unique)
    page = get()
    jobs = page["jobs"]
    demand(type(jobs) is list and type(page["total_count"]) is int and page["total_count"] == len(jobs))
    for label, (conclusion, required_steps) in ORIGINAL.items():
        matching = [j for j in jobs if j["name"] == prefix + label]
        demand(len(matching) == 1 and type(matching[0]["run_id"]) is int
               and matching[0]["run_id"] == run and matching[0]["status"] == "completed"
               and matching[0]["conclusion"] == conclusion)
        steps = matching[0]["steps"]
        demand(type(steps) is list)
        for name, result in required_steps.items():
            matches = [step for step in steps if step["name"] == name]
            demand(len(matches) == 1 and matches[0]["status"] == "completed"
                   and matches[0]["conclusion"] == result)


def validate(env, *, now, retry=job_history):
    product, source, tag = env["PRODUCT"], env["SOURCE_SHA"], env["RELEASE_TAG"]
    package, _ = PACKAGE[product]
    attempt = env["GITHUB_RUN_ATTEMPT"]
    demand(env["GITHUB_REPOSITORY"] == ROOT and env["GITHUB_REF"] == "refs/heads/main"
           and env["GITHUB_REF_PROTECTED"] == "true" and attempt in ("1", "2"))
    demand(all(re.fullmatch(NONCE, env[k]) for k in ("GITHUB_RUN_ID", "DRAFT_RELEASE_ID"))
           and all(re.fullmatch(SHA, env[k]) for k in ("GITHUB_SHA", "SOURCE_SHA"))
           and re.fullmatch(re.escape(package) + r"-v[0-9]+[.][0-9]+[.][0-9]+", tag))
    run, draft = int(env["GITHUB_RUN_ID"]), int(env["DRAFT_RELEASE_ID"])
    image_name = f"ghcr.io/bonzar/{package}"
    image = env["IMAGE"]
    digest = image.split("@")[-1]
    demand(image == image_name + "@" + digest and re.fullmatch(DIGEST, digest))
    raw = env["PUSH_CHECKPOINT"]
    demand(len(raw) <= 4000)
    checkpoint = json.loads(raw, object_pairs_hook=unique)
    expected = dict(product=product, repo=ROOT, workflow=WORKFLOW, source=source,
                    workflow_sha=env["GITHUB_SHA"], tag=tag, image=image,
                    staged=f"{image_name}:{tag}-{run}", run=run, draft=draft)
    demand(type(checkpoint) is dict and checkpoint.keys() == expected.keys() | {"epoch", "payload", "transfer"}
           and all(type(checkpoint[k]) is type(v) and checkpoint[k] == v for k, v in expected.items()))
    demand(type(checkpoint["epoch"]) is int and 0 <= now - checkpoint["epoch"] <= MAX_AGE
           and all(re.fullmatch(r"[a-f0-9]{64}", checkpoint[k]) for k in ("payload", "transfer")))
    if attempt == "2":
        # No retroactive signer authorization and no redispatch using a new
        # source. Require failed signing step on the exact previous attempt.
        demand(env["GITHUB_EVENT_NAME"] in ("pull_request", "workflow_dispatch")
               and env["GITHUB_SHA"] == source)
        retry(product, run)
    return image_name, digest


def owner_ticket(env):
    # Authenticity comes from the protected owner job's direct needs
    # output. The hash binds that output to exactly this execution attempt.
    binding = "craft-attest-draft-v1\n" + env["GITHUB_RUN_ID"] + "\n" + env["GITHUB_RUN_ATTEMPT"] + "\n" + env["PUSH_CHECKPOINT"]
    return hashlib.sha256(binding.encode("utf8")).hexdigest()


if __name__ == "__main__":
    try:
        args = sys.argv[1:]
        promoting = args == ["--verify-retry-promotion"]
        owner = args == ["--record-owner-admission"]
        demand(not args or owner or promoting)
        if promoting:
            demand(os.environ["GITHUB_RUN_ATTEMPT"] == "2" and
                   os.environ["GITHUB_EVENT_NAME"] == "pull_request")
        image_name, digest = validate(os.environ, now=int(time.time()))
        if not promoting:
            ticket = owner_ticket(os.environ)
            if not owner:
                demand(os.environ.get("OWNER_TICKET") == ticket)
            with open(os.environ["GITHUB_OUTPUT"], "a") as out:
                if owner:
                    print(f"owner_ticket={ticket}", file=out)
                else:
                    print(f"image_name={image_name}\nimage_digest={digest}", file=out)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        raise SystemExit("Attestation checkpoint refused; no signing attempted.") from None
