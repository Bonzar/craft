#!/usr/local/bin/python3 -I
"""Read-only OIDC probe. No Portainer credentials or write handler."""
import base64
import json
import os
from pathlib import Path
import pwd
import signal
import sys


class ReceiverDeadline(Exception):
    pass


class ReleaseProofFailed(Exception):
    pass


def expire(*_):
    raise ReceiverDeadline

COMMAND = "configured-base-test-oidc"
ORIGINAL = "/fixture/gate-original"
ROOT = Path("/fixture/oidc")
ACCOUNT = "assertion-cfg-base-test-deploy"


def verify_payload(raw, policy, identity, artifact):
    from base_test_release_proof import unique

    if not 0 < len(raw) <= 18000:
        raise ValueError("request_size")
    request = json.loads(raw, object_pairs_hook=unique)
    if type(request) is not dict or set(request) != {"identity", "descriptor"}:
        raise ValueError("request_shape")
    descriptor_bytes = base64.b64decode(request["descriptor"], validate=True)
    if descriptor_bytes != policy["descriptor"].encode("ascii"):
        raise ValueError("unexpected_descriptor")
    identity(request["identity"], descriptor_bytes, revision=policy["revision"],
             direct_job_claims=policy["direct_job_claims"])
    artifact(json.loads(descriptor_bytes))


def main():
    command = os.environ.get("SSH_ORIGINAL_COMMAND")
    uid = os.getuid()
    if (not uid or uid != os.geteuid() or pwd.getpwuid(uid).pw_name != ACCOUNT
            or sys.argv[1:] != ["-c", sys.argv[0]]):
        return 1
    if command != COMMAND:
        os.execv(ORIGINAL, [ORIGINAL, "-c", ORIGINAL])
    try:
        signal.signal(signal.SIGALRM, expire)
        signal.alarm(75)
        sys.path[:0] = [str(ROOT / "code"), str(ROOT / "deps")]
        from base_test_oidc import VerifierUnavailable, verify_identity
        from base_test_release_proof import verify_artifact

        policy = json.loads((ROOT / "policy.json").read_text())

        def artifact(descriptor):
            try:
                verify_artifact(
                    descriptor, gh_path=ROOT / "gh", gh_sha256=policy["gh_sha256"],
                    signer_sha=policy["signer_sha"], image_bundle=ROOT / "image.bundle.jsonl",
                    receipt=ROOT / "craft-oci-receipt.json", receipt_bundle=ROOT / "receipt.bundle.jsonl",
                    release=tuple(policy["release"]),
                )
            except ReceiverDeadline:
                raise
            except Exception:
                raise ReleaseProofFailed from None

        verify_payload(sys.stdin.buffer.read(18001), policy, verify_identity, artifact)
    except ReceiverDeadline:
        print("base_test_oidc_receiver_deadline")
        return 1
    except ReleaseProofFailed:
        print("base_test_oidc_release_proof_failed")
        return 1
    except Exception as failure:
        status = ("base_test_oidc_verifier_unavailable"
                  if type(failure).__name__ == "VerifierUnavailable" else "base_test_oidc_denied")
        print(status)
        return 1
    finally:
        signal.alarm(0)
    print("base_test_oidc_verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
