# Proposed same-card owner correction binding (default off)

Base 9.3.1 already verifies an HMAC over the method, exact path, lane,
SHA-256 of the entire body, configured owner digest, expected revision,
issued time, expiry and nonce. The expiry is 15 seconds; Base reserves the
nonce transactionally. Visual's signer is service-only. The existing graph
remove/preview authorization is not authorization to correct a card.

## Command and admission

A future explicitly admitted correction operation can reuse the same proof
format and provisioned per-lane keys, with a distinct purpose/path (not
currently allowlisted). Its exact signed JSON body must contain a schema
identifier, stage, canonical Base scope, thought ID, expected semantic
version, expected correction revision, expected deployment/reset revision,
request ID, and the exact correction (text and/or structured event date).
The existing signed body digest binds every one of these fields; no second
client-supplied digest is necessary. Reject unknown and duplicate fields.
The signer may sign this command only after the existing, verified owner
ingress authorizes **this exact intent** and scope; it is not a signing
oracle. Validate body stage against authenticated lane; resolve scope via a
trusted signer-side entitlement and validate the target card's canonical
scope against it in the same Base transaction. A scope string supplied by
the client does not confer authority.

The missing pieces are a correction-specific owner action at the trusted
ingress, trusted owner-to-canonical-scope entitlement, and correction
write dispatch that compares the protected reset/release binding and both
card revisions. Neither raw ingested speaker metadata nor a Visual session
identifier proves owner identity or scope. No new key, enabled route, permission,
or deployment is introduced by this contract.

## Write and evidence

Under the existing owner transaction and lane release binding, reserve the
fresh proof nonce, check scope and revisions, and write an immutable
owner-correction record plus its dependent recheck outbox entries atomically.
The audit includes lane, canonical scope, owner digest, ID, semantic version,
correction revision, exact request digest and request ID, changed fields and
before/after material, with server-recorded time. The signed correction
record is a **separate owner basis**, not an utterance, original citation,
or model verification. Never modify original raw rows, original thought
payload bytes or their pinned citation spans. Current projection may point
to the correction record separately. Invalid scope, changed body, expiration,
or wrong lane/path must leave both audit and outbox untouched.

A replay with the same nonce is rejected. Retrying the exact operation with
a fresh nonce and same request ID returns its original receipt (after current
owner/lane/scope authorization); different material with that request ID
conflicts. Verify idempotency before evaluating old card revision fences;
retain the deployment/reset generation binding so an old grant cannot
survive a reset. Only a semantic change in reality creates a new thought
version; a recording correction advances only its correction revision.

The current prototype's raw owner event assumption is superseded by this
contract; do not expose that prototype as a write route. The narrow contract
test exercises only existing signer/verifier/nonce primitives with synthetic
data and establishes that a proposed path is not admitted without the matching signature and opt-in policy.

### Optional trusted configuration member (proposed, not wired)

`owner_correction_entitlement`: absent by default; one exact object per
already bound lane: `{"owner_sha256":"<existing owner digest>","lane":"test","canonical_scope":"<exact Base scope ID>"}`.
Provision via the same trusted deployment authority as the existing owner
policy; never through the correction request, regular capture, or plugin
configuration. This introduces no new key or owner and does not imply a
wildcard or shared scope. An absent, malformed, wrong-owner or cross-lane
binding denies the action. Both requested scope and the Base-resolved
current target scope must precisely match the bound scope. Make that check
inside the mutation transaction; this component does not verify HMAC,
freshness, route, or nonce itself and cannot replace the existing verifier.

The candidate Base adapter accepts `PUT /api/v1/graph-nodes/correct` on its
existing loopback owner listener only when the protected operator policy has
a valid entitlement. No Visual public ingress or UI control is enabled by
this patch. Current fixture signs the complete request with the actual
Visual signer and exercises the Base ASGI handler and SQLite transaction;
it does not expose or provision a machine-level root-owned policy file.
The source-only resolver rejects generic, mixed, missing and changed
provenance. A client acquires the ruling release/reset revision over a
trusted signed preparation path; the fixture uses its own
local synthetic release identity.

The prepare request accepts only a card ID from an authorized browser (server-
chosen stage, existing session, exact Origin and existing session CSRF).
The signed loopback prepare is read-only; it resolves canonical scope, current
semantic version and correction revision in Base. The commit fence includes
those values plus release/reset generation, so a successful correction makes
the old prepare stale. Base returns 409 on a fresh proof that reuses a stale
prepare; same-nonce replay remains 403. The new browser adapter is unmounted
pending verified deployment provisioning and an admitted lane transport.

Visual's browser pair is registered by `BrowserOwnerAPI` only with an
explicit same-lane `CorrectionOwnerBridge` minted by protected composition.
Prepare and commit each validate the current owner cookie, same Origin and
session CSRF; the single-use selection ticket binds that session to the
server-computed ID/scope/revisions. It permits precisely one commit attempt.
A stale, separately issued ticket produces a 409 with a user-facing message.
No automatic retry should be made; the UI must show this message near the
card and request a fresh prepare only after the owner retries.

Stock mounts still required (not enabled): use the existing protected Visual
deployment composition to read/validate the same lane's owner entitlement;
provide the current loopback Base write credential and existing owner
signer for exactly the two correction paths with separate path scopes;
construct `CorrectionOwnerBridge` from those trusted callbacks and only
forward the sanitized response/error decoding to the owner controls. The
ordinary remove/preview bridge currently cannot be supplied as this route's
signer transport unchanged: it is narrowly allowlisted for graph removal.
The test uses the existing signer implementation in a fixture without
introducing credentials or opening public ingress. No card UI control is
bundled by this candidate.
