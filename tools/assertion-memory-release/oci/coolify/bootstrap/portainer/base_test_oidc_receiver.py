#!/usr/local/bin/python3 -I
"""Read-only OIDC probe. No Portainer credentials or write handler."""
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import signal
import sys
import time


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


FILES = {
    "public-jwks.json", "verified-trusted-root.jsonl", "oci-index.raw",
    "image.bundle.jsonl", "craft-oci-receipt.json", "receipt.bundle.jsonl",
}


def verify_snapshot(root, policy, now=None):
    """Policy and public trust data are mounted from the local installer."""
    now = int(time.time()) if now is None else now
    snapshot = policy["snapshot"]
    start, end = snapshot["created_at"], snapshot["expires_at"]
    if (type(start) is not int or type(end) is not int
            or not start <= now < end <= start + 3600
            or snapshot["issuer"] != "https://token.actions.githubusercontent.com"
            or snapshot["tuf_origin"] != "https://tuf-repo.github.com"
            or snapshot["registry"] != "https://ghcr.io"
            or set(snapshot["sha256"]) != FILES):
        raise ValueError("untrusted_or_expired_snapshot")
    for name, digest in snapshot["sha256"].items():
        if sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError("snapshot_checksum_mismatch")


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
        from base_test_oidc import SnapshotKeys, verify_identity
        from base_test_release_proof import verify_artifact

        policy = json.loads((ROOT / "policy.json").read_text())
        verify_snapshot(ROOT, policy)
        keys = SnapshotKeys(json.loads((ROOT / "public-jwks.json").read_text()))

        def identity(token, descriptor_bytes, **expected):
            return verify_identity(token, descriptor_bytes, key_client=keys, **expected)

        def artifact(descriptor):
            try:
                verify_artifact(
                    descriptor, gh_path=ROOT / "gh", gh_sha256=policy["gh_sha256"],
                    signer_sha=policy["signer_sha"], image_bundle=ROOT / "image.bundle.jsonl",
                    receipt=ROOT / "craft-oci-receipt.json", receipt_bundle=ROOT / "receipt.bundle.jsonl",
                    release=tuple(policy["release"]), image_manifest=ROOT / "oci-index.raw",
                    trusted_root=ROOT / "verified-trusted-root.jsonl",
                )
            except ReceiverDeadline:
                raise
            except Exception:
                raise ReleaseProofFailed from None

        verify_payload(sys.stdin.buffer.read(18001), policy, identity, artifact)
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
