"""One intra-job retry only after bounded, authenticated absence checks."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

REPO = "Bonzar/craft"
WORKFLOW = REPO + "/.github/workflows/prepare-craft-release-image.yml"
ISSUER = "https://token.actions.githubusercontent.com"
REF = "refs/heads/main"
PRODUCTS = {"base": "assertion-memory", "visual": "assertion-memory-visual"}
DELAY = (0, 2, 5)
# Publish has a 15m hard cap. Use at most 12m from the first step,
# reserving 3m for the retry (120s), exact ref+bundle checks (36s),
# and step scheduling/cleanup slack (24s).
LATEST_RETRY_START = 9 * 60


class Stop(Exception):
    """Fixed public status only; do not report response contents."""


def require(yes, code):
    if not yes:
        raise Stop(code)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "ambiguous_readback")
    return result


def parse_http(raw):
    header, sep, body = raw.replace("\r\n", "\n").partition("\n\n")
    lines = header.splitlines()
    require(bool(sep) and bool(lines), "unreadable_readback")
    status = re.fullmatch(r"HTTP/(?:[12](?:[.]\d)?) (\d{3})(?: .*?)?", lines[0])
    require(status is not None, "unreadable_readback")
    code = status[1]
    require(code not in ("401", "403"), "readback_denied")
    require(code == "200", "unconfirmed_readback")
    links = [line.partition(":")[2].strip() for line in lines[1:]
             if line.partition(":")[0].strip().lower() == "link"]
    allowed_notice = ('<https://docs.github.com/en/rest/about-the-rest-api/api-versions>; '
                      'rel="deprecation"; type="text/html"')
    require(links in ([], [allowed_notice]) and
            not any(line[:1].isspace() for line in lines[1:]), "ambiguous_pagination")
    require(len(body) <= 131072, "unreadable_readback")
    return json.loads(body, object_pairs_hook=unique)


def run(args):
    return subprocess.run(args, check=False, capture_output=True, text=True, timeout=18)


def get(path):
    response = run(["gh", "api", "--hostname", "github.com", "--method", "GET",
                    "--include", f"repos/{REPO}/{path}"])
    data = parse_http(response.stdout)
    require(not response.returncode, "unconfirmed_readback")
    return data


def verify(image, sha, bundle=None, *, source=None):
    command = ["gh", "attestation", "verify", f"oci://{image}", "--repo", REPO,
               "--cert-oidc-issuer", ISSUER, "--signer-workflow", WORKFLOW,
               "--signer-digest", sha, "--source-ref", REF, "--deny-self-hosted-runners"]
    if source:
        command += ["--source-digest", source]
    if bundle:
        command += ["--bundle", str(bundle)]
    return run(command).returncode == 0


def metadata(env):
    name = "ghcr.io/bonzar/" + PRODUCTS[env["PRODUCT"]]
    digest, image, sha = (env[k] for k in ("IMAGE_DIGEST", "IMAGE", "GITHUB_SHA"))
    require(env["GITHUB_REPOSITORY"] == REPO and env["GITHUB_REF"] == REF and
            env["GITHUB_REF_PROTECTED"] == "true" and env["GITHUB_RUN_ATTEMPT"] == "1",
            "unexpected_workflow_binding")
    require(re.fullmatch("[a-f0-9]{40}", sha) and
            re.fullmatch("sha256:[a-f0-9]{64}", digest) and image == f"{name}@{digest}",
            "unexpected_image_binding")
    return image, digest, sha


def bundle_path(env, prefix):
    raw = env.get(prefix + "_BUNDLE", "")
    if not raw:
        return None
    root = Path(env["RUNNER_TEMP"]).resolve(strict=True)
    value = Path(raw)
    path = value.resolve()
    require(value.is_absolute() and path.is_relative_to(root) and path != root,
            "unexpected_bundle_path")
    return path


def action_result(env, prefix, verifier=verify):
    image, _, sha = metadata(env)
    require(env.get(prefix + "_OUTCOME") == "success", "no_successful_attestation_action")
    ident, url = (env.get(prefix + "_" + name, "") for name in ("ID", "URL"))
    path = bundle_path(env, prefix)
    require(re.fullmatch("[a-zA-Z0-9_-]{1,80}", ident) and
            url == f"https://github.com/{REPO}/attestations/{ident}" and
            path is not None and path.is_file() and path.stat().st_size > 0,
            "missing_successful_action_receipt")
    require(verifier(image, sha, path), "action_bundle_not_verified")
    return url


def current_main(reader, sha):
    ref = reader("git/ref/heads/main")
    require(ref.get("ref") == REF and ref.get("object", {}).get("type") == "commit" and
            ref["object"].get("sha") == sha, "stale_protected_main")


def retry_budget(env, monotonic):
    stamp = env.get("PUBLISH_BUDGET_START", "")
    require(re.fullmatch(r"[0-9]{1,14}", stamp), "missing_retry_budget")
    elapsed = monotonic() - int(stamp)
    require(0 <= elapsed <= LATEST_RETRY_START, "insufficient_retry_budget")


def decide(env, reader=get, verifier=verify, sleep=time.sleep, monotonic=time.monotonic):
    outcome = env.get("FIRST_OUTCOME")
    if outcome == "success":
        return "false"  # Keep the stock success path independent of retry metadata and network.
    require(outcome == "failure", "no_failed_signing_action")
    image, digest, sha = metadata(env)
    require(env.get("SOURCE_SHA") == sha and env.get("GITHUB_EVENT_NAME") == "pull_request",
            "nonordinary_release_ref")
    retry_budget(env, monotonic)
    current_main(reader, sha)
    path = bundle_path(env, "FIRST")
    partial = bool(env.get("FIRST_ID") or env.get("FIRST_URL") or
                   (path is not None and path.exists()))
    # A pinned action reports the output path before signing. The path alone,
    # when no file exists, is not a receipt or a positive partial publication.
    for delay in DELAY:
        if delay:
            sleep(delay)
        response = reader(f"attestations/{digest}?per_page=100")
        attestations = response.get("attestations")
        require(type(attestations) is list, "unreadable_readback")
        if attestations:
            if verifier(image, sha, source=sha):
                raise Stop("prior_matching_signature_present")
            raise Stop("present_but_unverifiable_signature")
        require(not partial, "partial_action_result_not_confirmed")
    current_main(reader, sha)
    retry_budget(env, monotonic)  # Readback may have consumed the remaining slack.
    return "true"  # Observed bounded empty readback, not a transient-error diagnosis.


def finish(env, verifier=verify, reader=get):
    initial = env.get("FIRST_OUTCOME")
    retry = env.get("RETRY_OUTCOME")
    if initial == "success":
        require(retry == "skipped", "unexpected_extra_signing_action")
        # This is the stock official action output. The existing finalize,
        # promotion and TEST verification gates still enforce the release contract.
        url = env.get("FIRST_URL", "")
        require(bool(url) and not any(c in url for c in "\r\n"), "missing_successful_action_receipt")
        return url
    require(initial == "failure" and retry == "success", "attestation_retry_exhausted")
    _, _, sha = metadata(env)
    require(env.get("SOURCE_SHA") == sha and env.get("GITHUB_EVENT_NAME") == "pull_request",
            "nonordinary_release_ref")
    current_main(reader, sha)
    return action_result(env, "RETRY", lambda image, signer, bundle:
                         verifier(image, signer, bundle, source=sha))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["decide"]:
            key, value = "retry", decide(os.environ)
        elif sys.argv[1:] == ["finish"]:
            key, value = "attestation_url", finish(os.environ)
        else:
            raise Stop("unknown_invocation")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as out:
            print(f"{key}={value}", file=out)
    except Stop as e:
        raise SystemExit(f"OCI attestation withheld: {e}") from None
    except (OSError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError):
        raise SystemExit("OCI attestation withheld: unreadable_evidence") from None
