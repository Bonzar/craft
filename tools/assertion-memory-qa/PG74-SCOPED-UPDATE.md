# Scoped PostgreSQL UPDATE contract, pending runtime integration

## SQLite reference
The normal machine capture route enters capture_batch.run_next. In the managed profile it installs native_checked_window_slot and the stock eligibility predicate on TracedThoughtWorker. The source window separates events by scope, extracts frozen evidence, and opens a reviewed catalog. native_assertion_check._update_candidate only offers UPDATE for an eligible timeless assertion with a current, readable head. For a previously published head, the source must be from the same scope and session, in a completed batch from the same stream, with an earlier delivery sequence. Existing batch-local candidates are handled by the prospective projection. Native Main chooses NEW, REPEAT, or one eligible UPDATE. An independent Checker binds the proposed replacement to its exact draft, source and leased claim. ProspectiveBatch.prewrite and the atomic source publication revalidate the write set. ThoughtStore.publish compares expected_version with the current head and pins every basis.

## Proposed first PG slice
Use the existing authenticated capture entry and an explicitly admitted, private scoped dispatcher. Begin with one complete timeless correction per source receipt and a previously committed head. Reuse the stock NEW/REPEAT/UPDATE decision and independent review boundary. Keep the UPDATE target inside the catalog built from the signed scope, producer stream and epoch, and durable source receipts. No client can supply a raw target to a publication routine. Leave unsupported shapes held under the existing policy. The existing mixed-pair legacy worker is insufficient: its two publication sinks create v1 only. The variable profile holds all packages. The separate pg_current_update_worker.update_one accepts an explicit head and has no binding in ordinary startup.

At commit, fence the exact job, lease token and expiry, batch and receipt identity, session/scope, and current head. Use a transaction to publish one version, exact source quote and predecessor basis, then complete the job and its receipt together. If the head advances after review, refreeze and independently recheck against that new head before committing. Preserve idempotent replay and keep different heads and scopes free of an unrelated head lock. No broad ACL, external graph write endpoint or automatic promotion of held batches.

## Red integration contract
Prepare a fresh disposable Unix-socket-only PG17 database named assertion_pg73_sol_fixture, using the established isolated TEST roles and migrations 1–74. Seed only the synthetic UPDATE lane in that disposable DB:
    ASSERTION_PG72_FIXTURE_RUN=update-contract python3 -B tools/assertion-memory-qa/pg72_runtime_regression.py seed legacy_pair

Apply its output only to the disposable fixture. From the checkout root:
    ASSERTION_PG74_UPDATE_FIXTURE=/absolute/disposable/socket PYTHONPATH="$PWD" \
      python3 -B tools/assertion-memory-qa/test_pg74_scoped_update_contract.py -v

The test publishes v1 through the existing authenticated pair path, obtains two acknowledged corrections in that same scope, and reaches the current dispatch boundary. It is intentionally red: both corrections remain waiting_origin with zero attempts and the head is still v1. Once a scoped UPDATE route is approved, run this exact input through its ordinary private worker composition with a deterministic checked-Main and Checker wire. Keep the readback assertions for the same thought ID, v2 and v3, predecessor version and exact source spans. The subsequent acceptance matrix must also verify that a superseded lease and a foreign scope leave the entire graph and completion records intact, a replay leaves counts unchanged, and a blocked commit for one head does not stop a second independent head from completing through a third observer. The red fixture does not assert that these future acceptance cases have passed.

## Verified non-writing slice
Set ASSERTION_PG74_UPDATE_BOUNDARY_ONLY=1 on a fresh fixture to verify the safe input preparation separately. The QA observer derives the candidate from the receipt's own session and scope and calls the existing private freeze routine in a rolled-back transaction. It gets the exact correction event and current v1 payload. The same batch gives no result to a wrong session or scope. The ordinary capture role cannot claim either waiting_origin row through claim_current_update. No lease, active slot or update receipt appears. This is observer-only QA code; it does not expose the private freeze function to a runtime login.

The existing signed permit binds the full configuration, including its mode. In ordinary runtime, legacy_pair allows the pinned attributed-pair processor and variable_held intentionally admits receipts without source dispatch. Neither mode conveys promotion authority for a held correction. The existing private UPDATE functions expect a leased job and the existing claim path requires waiting_model. Substituting either mode or changing job status to reach that code would not establish that the specific receipt was admitted for UPDATE. A separately reviewed scoped dispatch/promotion contract is needed before adding that transition. It must also supply stable recovery after expiry or head drift without acknowledging the correction as published. No new dispatcher, SQL grant, reverse migration, or live service change was introduced by this diagnostic.

## Historical unsigned attempt-envelope fixture

The current OpenSSL launch verifier accepts exactly purpose, stage, release, generation, config digest, mount digest, issued time and expiry. Signed configuration also pins the session, scope and launch mode. Neither structure can describe one leased correction, its prior head or its reviewed publication. There is no current separate attempt-permit path. Do not add fields to that legacy format or reinterpret the existing TEST modes.

The unsigned QA types in pg74_scoped_update_permit_contract.py model a distinct proposed purpose. The attempt binds the signed TEST launch and its distinct scoped_update mode, exact correction receipt (batch, event, stream, epoch, delivery sequence and receipt hash), prior thought ID/version/content hash, lease event/token/expiry and reviewed material hash. No signature is created or accepted by the fixture. Existing runtime still rejects the proposed mode and additions to the existing permit.

The unsigned model records the input invariants. Its ProposedPermit name represents the earlier fixture only. A release signature must protect the exact isolated TEST profile. An ordinary correction must use an internal transaction record, not a separate externally signed permit. See the database fixture below.

Run the non-model fixture from the repository root:
    PYTHONPATH="$PWD/tools/assertion-memory-qa:$PWD" python3 -B -m unittest -v test_pg74_scoped_update_permit_contract

## Internal attempt receipt, disposable database only

The release/profile admission, represented by the existing signed launch permit, remains outside the mutation transaction. After that admission, Base owns the ordinary source receipt, lease and reviewed material. The future scoped worker must derive the target from a frozen authorized catalog and atomically verify the source, lease and current head when recording its planned effect or publishing. No per-correction signing round trip is required.

The isolated SQL fixture in fixtures/pg74_inner_update_receipt.sql checks actual PostgreSQL source and message receipts, scoped authority, current head, active lease, exact receipt fingerprint and quote range. It stores one internal attempt binding per correction. Parallel repeats return the existing binding and changed material for the same correction is refused. This table is an attempt witness, not a completion receipt or an authorization for mutation. Its writer is the setup role only. No runtime role or existing mode receives new privileges. The opaque reviewed-material hash in this fixture is synthetic; a future admitted dispatcher must obtain it from the checked proposal and bind it to publication.

To reproduce, prepare a fresh Unix-socket-only PG17 database named assertion_pg73_sol_fixture with the established isolated roles and PG1–74 fixture bootstrap. Apply the SQL fixture as the disposable database owner, then from the checkout root:
    PYTHONPATH="$PWD" python3 -B tools/assertion-memory-qa/pg74_inner_update_receipt_regression.py /absolute/disposable/socket

The regression admits the base fixture and corrections through the existing private review SQL and claims the two correction leases as the existing capture role. It uses the setup role only to exercise the new fixture table. Expiry uses a fixture-local job clock edit. A failed transaction leaves no attempt record. Both exact source quotes are preserved, but the thought stays at v1 and the ordinary update table stays empty. The current signed profiles still do not authorize a scoped UPDATE dispatcher. An admitted composition and a transaction combining the accepted attempt with publication and terminal completion remain necessary for v2/v3.

## Disposable scoped publication transaction

Apply fixtures/pg74_scoped_update_transaction.sql after the internal receipt fixture, only in the same disposable Unix-socket PG17 TEST cluster. It adds a separate unprivileged login with schema USAGE and EXECUTE on just qa_publish_scoped_update. It can neither query application tables nor call the old publication functions. Existing role ACLs and runtime modes stay intact.

The fixture-owned admission record pins the one expected login, profile digest, batch, exact correction receipt hash, session/scope, permitted head and expiry. That synthetic record stands in for approved launch authority. It is seeded by the test and is never derived from untrusted caller values. The entrypoint checks that scope and receipt, fences the lease and head using the internal attempt contract, and invokes the existing guarded publication and completion in the same transaction. The worker login invokes only the new entrypoint. The existing capture login separately acquires and refreshes the fixture leases.

From the checkout root with Base dependencies installed, run against the same empty disposable database after applying both fixture SQL files:
    PYTHONPATH="$PWD" python3 -B tools/assertion-memory-qa/pg74_scoped_update_transaction_regression.py /absolute/disposable/socket

The test uses a deterministic plan and the existing version sink. It checks exact v2/v3 source spans and predecessor pins, that stale v1 needs refreezing after v2, and that exact replay produces no write. It also verifies no writes for profile/scope/session/receipt/lease failures, no orphan attempt when the old publication denies, and complete rollback when the caller aborts before commit. All publication sessions use the dedicated test login. No signed profile, live worker dispatch, model review, or automatic promotion of waiting_origin is proved by this fixture. Those remain a separate authorized runtime integration.

## Local scheduler composition

Apply fixtures/pg74_scoped_update_dispatch.sql last, after the two receipt/publication fixtures. It replaces the disposable worker login's direct fixture publication privilege with one scoped entrypoint for selection, claim, refresh and publication. The two original runtime modes still use their unchanged startup bindings. Only the integration test constructs ScopedUpdateReviewWorker explicitly and hands it to the existing SourceScheduler. Scope, profile digest and exact source/target binding are seeded in the disposable database; they are not a signature or a permitted runtime configuration.

The claim locks an exact fixture admission and verifies the actual correction receipt and frozen head. Promotion and claim commit together. A failed claim rolls back promotion. Expired claims may be reclaimed solely under the same admission; the replacement must still own the job before commit. The worker uses the existing checked UPDATE planner, a bounded one-head catalog derived from the admitted source, and the fixture transaction for the final write and completion. Scheduler controls continue to use the ordinary capture connection. The dedicated fixture role never receives grants to tables or stock functions.

With an empty disposable PG17 TEST database and those three fixture SQL files, seed only the synthetic lane as in the red integration contract, then run:

    ASSERTION_PG74_UPDATE_FIXTURE=/absolute/disposable/socket PYTHONPATH="$PWD" \
      python3 -B tools/assertion-memory-qa/test_pg74_scoped_scheduler_fixture.py -v

This regression starts with authenticated batch intake, demonstrates that the two corrections began as waiting_origin, and forces one held claim to expire. It then drives both through the local scheduler. Both workers initially see v1; the v3 correction must refreeze against v2 after the first publication. It checks old-lease and foreign-scope refusal, both exact quotations and predecessor IDs, replay of the original API receipts, no new work on scheduler replay and no retained slot at completion. The red integration test still applies to the unmodified existing launch modes. A protected signed profile, authorization of the production-grade selector and lease recovery policy, and real independent native model qualification remain separate.
