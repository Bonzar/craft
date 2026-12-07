"""Inactive GitHub Actions identity policy for the Base TEST receiver."""
from hashlib import sha256
import re

import jwt

ISSUER = "https://token.actions.githubusercontent.com"
JWKS = ISSUER + "/.well-known/jwks"
REPOSITORY = "Bonzar/craft"
ENVIRONMENT = "configured-release-base-test"
WORKFLOW = REPOSITORY + "/.github/workflows/configured-base-release.yml@refs/heads/main"
SUBJECT = f"repo:{REPOSITORY}:environment:{ENVIRONMENT}"


class VerifierUnavailable(RuntimeError):
    pass


def audience(descriptor_bytes):
    if not isinstance(descriptor_bytes, bytes) or not 0 < len(descriptor_bytes) <= 768:
        raise ValueError("invalid_descriptor_length")
    return "craft:base:test:deployment:sha256:" + sha256(descriptor_bytes).hexdigest()


class SnapshotKeys:
    """Use only trusted locally staged keys, never token-supplied key material."""

    def __init__(self, data):
        self.keys = jwt.PyJWKSet.from_dict(data).keys

    def get_signing_key_from_jwt(self, token):
        header = jwt.get_unverified_header(token)
        selected = [key for key in self.keys if key.key_id == header.get("kid")
                    and key.algorithm_name == "RS256" and key.public_key_use in (None, "sig")]
        if not header.get("kid") or len(selected) != 1:
            raise jwt.PyJWTError("unknown_offline_signing_key")
        return selected[0]


def verified_claims(token, descriptor_bytes, *, revision, key_client=None):
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("invalid_trusted_revision")
    if not isinstance(token, str) or not 0 < len(token) <= 16384:
        raise ValueError("invalid_identity")
    expected = {
        "repository": REPOSITORY,
        "repository_id": "1260097465",
        "environment": ENVIRONMENT,
        "ref": "refs/heads/main",
        "workflow_ref": WORKFLOW,
        "workflow_sha": revision,
        "sha": revision,
        "runner_environment": "github-hosted",
        "run_attempt": "1",
        "event_name": "workflow_dispatch",
    }
    client = key_client if key_client is not None else jwt.PyJWKClient(JWKS, timeout=5)
    try:
        key = client.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token, key.key, algorithms=["RS256"], issuer=ISSUER,
            audience=audience(descriptor_bytes), subject=SUBJECT,
            options={"require": [*expected, "iss", "aud", "sub", "exp", "iat", "nbf", "jti"],
                     "strict_aud": True},
        )
    except jwt.PyJWKClientConnectionError:
        raise VerifierUnavailable from None
    except jwt.PyJWTError:
        raise ValueError("unverified_identity") from None
    if any(claims.get(name) != value for name, value in expected.items()):
        raise ValueError("unexpected_workflow_identity")
    if claims["exp"] - claims["iat"] > 600:
        raise ValueError("excessive_identity_lifetime")
    return claims


def classify_direct(token, descriptor_bytes, *, revision, key_client=None):
    claims = verified_claims(token, descriptor_bytes, revision=revision, key_client=key_client)
    names = ("job_workflow_ref", "job_workflow_sha")
    if all(name not in claims for name in names):
        return "absent"
    if tuple(claims.get(name) for name in names) == (WORKFLOW, revision):
        return "self"
    return "mismatch"


def verify_identity(token, descriptor_bytes, *, revision, direct_job_claims, key_client=None):
    if direct_job_claims not in ("self", "absent"):
        raise ValueError("unverified_direct_claim_profile")
    observed = classify_direct(token, descriptor_bytes, revision=revision, key_client=key_client)
    if observed != direct_job_claims:
        raise ValueError("unexpected_direct_claim_profile")
    return (REPOSITORY, WORKFLOW, revision, ENVIRONMENT)


def apply_verified(command, descriptor_bytes, token, *, trusted_revision, direct_job_claims, config,
                   verify_artifact, read_stack, observe, reserve, put):
    """Bridge the protected SSH request to the inactive native PUT adapter."""
    from base_test_native_put import apply

    caller = verify_identity(token, descriptor_bytes, revision=trusted_revision, direct_job_claims=direct_job_claims)
    if caller != config["caller"]:
        raise ValueError("unexpected_receiver_caller")

    def verified(descriptor):
        verify_artifact(descriptor)
        return descriptor, caller

    return apply(command, descriptor_bytes, config, verified, read_stack, observe, reserve, put)


def verify_deploy_workflow_blob(workflow_revision, *, reviewed_blob, fetch_tree_blob):
    """Deployment design: one reviewed workflow blob may span many releases.

    Call with the signed workflow_sha after OIDC verification. The lookup
    must use the fixed repository and path at this immutable commit, with
    authenticated GitHub API provenance. No caller-provided blob is accepted.
    """
    if not all(re.fullmatch(r"[a-f0-9]{40}", value)
               for value in (workflow_revision, reviewed_blob)):
        raise ValueError("invalid_workflow_revision")
    path = ".github/workflows/configured-base-release.yml"
    if fetch_tree_blob(REPOSITORY, workflow_revision, path) != reviewed_blob:
        raise ValueError("unreviewed_workflow_content")
