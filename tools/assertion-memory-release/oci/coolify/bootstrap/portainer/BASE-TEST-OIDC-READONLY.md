# Base TEST OIDC read-only acceptance

Use the dedicated Base TEST receiver on craft-access-test. Before changing
it, verify the exact reviewed main commit, running receiver config hash,
effective sshd options, bind, image and scoped public key/host pin custody.
Confirm the approved HTTPS path to GitHub JWKS, Sigstore and GHCR by a
read-only check inside an isolated equivalent container. Stop if unavailable.

Stage the reviewed receiver script as executable receiver, the byte-exact
original gate as executable gate-original, and trust/{code,deps,gh,policy.json}
using the pinned installer and hash-locked wheelhouse. The trust directory
also carries the exact public image and receipt bundles and signed release
receipt. It contains no Portainer token/socket and no native PUT module.
Policy uses exact bytes from probe_oidc.py, the reviewed workflow revision,
and an explicitly approved direct_job_claims profile. A mismatch fails
closed. Do not infer policy from an unverified token. The closed SSH fixture
uses a synthetic RSA issuer key and an explicit proof stub to isolate the
SSH protocol from public services.

With the original Compose file list and verified local inputs, render
baseline and append compose.base-test-oidc-readonly.override.yaml with
BASE_TEST_OIDC_PROBE_DIR set to the reviewed staging directory. Compare the
rendered receiver configs to confirm the same bind, host key, authorized
key, read-only root and auth restrictions. Only the three read-only
mounts may differ. Before recreating, arm bounded host-side rollback:

    docker compose [original files] up -d --no-deps --no-build --pull never base-test-ssh-readonly

Apply that same command once with the override appended. Poll only the
dedicated receiver for running/listening and check effective options with
private stderr. Then dispatch the existing workflow on protected main with
tag=direct-oidc-preflight and its one validated direct_host if required.
Never repeat after dispatch. Restore using the baseline command above and
verify config hash, effective INFO settings and original listener. Remove
only the owned temporary stage after verified restoration.

Timing: the receiver caps the entire stdin/JWKS/two-provenance sequence at
75 seconds. Each provenance subprocess has 30 seconds and JWKS requests
have 5 seconds each. The client bounds SSH at 90 seconds after the token
request and gives the whole job three minutes. The receipt is a fixed enum
for token/runner, SSH transport or deadline, validation, verifier
availability, provenance failure or success. Never export stderr or JWTs.

## Separate automatic release contract

The manual diagnostic proves only the direct workflow_dispatch claims.
An automatic fixture must use workflow_run from the exact successful
first-attempt Base build and validate the upstream run, release identity
and published digest in the existing workflow. The signed token must bind
the calling workflow and exact pinned reusable job via job_workflow_ref
and job_workflow_sha, together with the Base TEST environment and the
digest-bound audience. Missing or unexpected reusable claims must fail.
Verify authoritative GitHub run data and reviewed workflow blobs before
authorizing the fixed action. Keep this path inert until its own fixture
and review, never reuse the manual receipt as deployment authorization.
