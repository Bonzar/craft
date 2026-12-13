# PG72 in the isolated Cloud fixture

The normal executable can start the sealed fixture with `--isolated-postgres`. It requires the existing signed review payload, exact migration ledger, eight ordinary PostgreSQL roles, a Unix socket and a separate protected configuration. Both HTTP listeners bind to loopback. The default production admission path retains its existing refusal.

`pg72_runtime_regression.py` generates a single synthetic scope for each invocation. The paired shell runner expects a local, read-only, network-disabled PostgreSQL container with the initialized synthetic database `assertion_final`, the PG72 roles and a socket volume. It uses a fresh test owner password and producer fingerprint. The held profile runs with the actual CLI and checks the machine relay, immutable replay, owner Visual authentication and refusal by the old worker. The legacy-pair profile calls the same executable main function with a scripted provider supplied by the test process and verifies the resident worker's two terminal receipts.

```bash
bash tools/assertion-memory-qa/run-pg72-runtime-regression.sh \
  "$ISOLATED_IMAGE" "$SYNTHETIC_PG_CONTAINER" "$PG_SOCKET_VOLUME" "$REPORT_DIRECTORY"
```

## Native question and maintenance regression

Use a separate empty `assertion_pg72_background_fixture` database with the same sealed migrations and role preflight. Mount the PostgreSQL socket at `/run/pg-fixture`, and point all eight ordinary connections at that fixture. Run `pg72_background_regression.py` in the sealed image with the preflight Base config. It admits one two-member ordinary source group, verifies scoped question reuse, runs the native no-effect consolidation worker on both heads, then checks exact replay, authority, graph rows and released capacity. Its provider responses are scripted. The regression invokes the native handlers for exact jobs independently of resident dispatch.

## SQLite migration rehearsal

Generate new data with `PYTHONPATH="$PWD" python3 -B tools/assertion-memory-qa/pg72_synthetic_sqlite.py "$SOURCE_FIXTURE"`. Use an empty synthetic database named `assertion_pg72_migration_fixture` on the isolated PG72 Unix socket. Pass the fixture through the read-only SQLite connection and run the migrator in the PG72 image, with a writable dedicated destination for the restored copy.

```bash
python3 -B tools/assertion-memory-qa/pg72_sqlite_rehearsal.py \
  "$SOURCE_FIXTURE" "$NEW_RESTORED_FIXTURE" --socket "$ISOLATED_PG_SOCKET_DIRECTORY"
```

The runner uses SQLite backup to include WAL state. PostgreSQL retains the complete quiescent rollback image and a native projection of records, source order and positions, graph links and versions, delivery and message receipts, plus source, question and maintenance queues. It verifies the native target inside the write transaction and after a retry. The injected error must leave neither work nor a migration receipt. Repeat of the same snapshot must verify the identical projection. A different snapshot must be rejected. Restore creates a new file and checks the frozen image and mapped state.

The restore command writes the pre-cutover SQLite snapshot to a fresh file. Its matching digest proves the snapshot's integrity. The fixture expressly reports `cutover_authorized=false`.

### Operator decision before restoring SQLite service

The existing release rollback controls the release artifact and configuration. The snapshot tool has no backend switch or proof that PostgreSQL has received no writes since migration. Before starting any SQLite writer on the restored snapshot, stop admission and workers through the existing controls and require independently verified evidence covering all committed PostgreSQL writes since the migration point. Compare the exact database, cutover identity and write history, including acknowledgements, graph and queue writes. A timestamp, a matching snapshot digest or equal row counts alone cannot establish that history.

If PostgreSQL accepted any post-migration write, or the absence of writes cannot be proven, keep PostgreSQL authoritative and keep admission and workers stopped until recovery is verified. Preserve the original PostgreSQL database and its exact compatible release, configuration, and role bindings. Use `pg_dump --format=custom` over the approved connection to preserve the database. Use `pg_restore --exit-on-error` in a separate compatible PostgreSQL database and check receipts and source positions, exact graph versions and provenance, queue states, schema and migration ledger. Recover role and connection bindings separately under their existing procedures. Resume on the verified PostgreSQL backend. Returning to SQLite in this case requires a separately specified and tested reverse migration or reconciliation.

### Post-write rollback regression

Use a disposable, Unix-socket-only PostgreSQL 17 fixture with the established TEST roles and empty `assertion_pg72_migration_fixture`. Create `source.sqlite3` with `pg72_synthetic_sqlite.py`, then use `pg72_sqlite_rehearsal.py` to populate the exact PG72 snapshot and apply the pinned forward schema through PG74. The test seeds its own synthetic `legacy_pair` lane after verifying the pre-write projection. The fixture root must contain both `source.sqlite3` and the Unix socket directory `socket`.

From the checkout root with the Base dependencies installed:

```bash
ASSERTION_PG74_ROLLBACK_FIXTURE="$FIXTURE_ROOT" PYTHONPATH="$PWD"   python3 -B tools/assertion-memory-qa/test_pg74_snapshot_rollback.py -v
```

The test makes one authenticated synthetic capture and publishes its pair with the stock deterministic provider. It demonstrates that the frozen SQLite image lacks the new receipts and graph versions, while the exact PostgreSQL rows remain available. Each run requires a fresh synthetic fixture.

## Live Sol gate

Use only the separately approved App Server socket and remote work directory. Mount the approved socket in the same isolated sealed run. Keep the existing PG fixture secret mount and use the preflight Base config. `pg72_sol_fixture_grants.py` emits only the synthetic lane grants for the single live scenario. Apply those grants only to the isolated PG72 fixture, then run:

```bash
python3 -B tools/assertion-memory-qa/pg72_sol_live.py \
  --socket "$APPROVED_SOCKET" --remote-workdir "$APPROVED_REMOTE_WORKDIR"
```

The runner uses the stock external capture cycle. The protocol requires GPT‑6.2‑Sol with no fallback and ephemeral read-only roles. A successful run reports the sealed generation, completed model turns, persisted thoughts, terminal source roles, exact replay and elapsed time. The deterministic provider used in the runtime regression supplies a separate result.
