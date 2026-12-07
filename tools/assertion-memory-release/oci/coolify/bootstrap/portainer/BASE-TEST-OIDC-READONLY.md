# Base TEST OIDC read-only acceptance

Use the dedicated Base TEST receiver on craft-access-test. Before changing
it, verify the exact reviewed main commit, running receiver config hash,
effective sshd options, bind, image and scoped public key/host pin custody.
Keep the receiver egress closed. The installer fetches public JWKS, Sigstore
and OCI proof inputs through its existing approved HTTPS path, with TLS and
without following unexpected redirects.

Stage the reviewed receiver script as executable receiver, the byte-exact
original gate as executable gate-original, and trust/{code,deps,gh,policy.json}
using the pinned installer and hash-locked wheelhouse. The trust directory
also carries public-jwks.json, the TUF-verified Sigstore root, raw digest-pinned
OCI manifest, exact public image and receipt bundles, and signed release receipt.
Bind each file to its SHA-256 in the root-owned, read-only policy. Record the
official issuer, TUF and registry origins plus the actual snapshot time and an
expiry of at most one hour. Load neither keys nor trust roots from SSH input.
An unknown key or expired/modified file requires a fresh installer snapshot.
It contains no Portainer token/socket and no native PUT module.
Policy uses exact bytes from probe_oidc.py, the reviewed workflow revision,
and an explicitly approved direct_job_claims profile. A mismatch fails
closed. Do not infer policy from an unverified token. The closed SSH fixture
uses a synthetic RSA issuer key but real offline OCI and release attestations.
This does not establish the exact claim profile of a real GitHub token.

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

Timing: the receiver caps stdin, local snapshot validation and both offline
provenance checks at 75 seconds. Each provenance subprocess has 30 seconds.
No network fetch is permitted by the read-only verification handler. The client bounds SSH at 90 seconds after the token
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

## Classify the direct job before opening the receiver window

Dispatch the existing Base Release workflow on protected main with
tag=direct-oidc-profile. Do not supply a destination. This branch runs in the
same job and TEST environment as direct-oidc-preflight, never receives the
SSH key, and prints only self, absent or mismatch. A missing token, failed
signature, incorrect binding, partial job identity or missing common claim
fails. Classification authorizes no SSH command and no deployment.

After review, merge only the reviewed PR head. Independently compare the
files for this lane on the resulting protected main commit with the reviewed
head and confirm the classifier run head SHA equals that main commit.
Pin policy.revision to the resulting protected main SHA, not the pre-merge
PR SHA. Cancel if main or any reviewed lane file drifts between these steps
and the one-time SSH dispatch.

After a signed self or absent result, set policy.direct_job_claims to that
exact enum. Fetch fresh official JWKS and TUF-verified Sigstore roots via
the installer, and checksum the six fixed proof files into the trusted
policy. The signed OCI and release proof must match the fixed descriptor.
Set the snapshot expiry at most one hour from acquisition, with enough
time remaining for one probe and restoration. Stage the root-owned policy
and artifacts outside live mounts. A mismatch receipt, absent proof or
expired snapshot leaves the existing receiver untouched.
