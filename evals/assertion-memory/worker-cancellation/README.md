# Native worker cancellation (offline integration witness)

This fixture starts the actual Base worker and actual Manager Unix WebSocket
gate in one disposable container, with a synthetic upstream peer and database.
It does not need Docker access from inside the fixture or any model/service
credentials. Use the existing cached Linux amd64 Base runtime image with
websockets 15.0.1 and select its exact image ID explicitly.

From repo root, check out the exact commit to test. The command reads only
tracked paths from `HEAD`, never local edits or untracked files. Use a Docker
CLI addressed to a local sandbox:

```sh
test "${BASE_IMAGE#sha256:}" != "${BASE_IMAGE}"
fixture=evals/assertion-memory/worker-cancellation/worker_cancel_witness.py
gateway=tools/assertion-memory-release/oci/coolify/bootstrap/manager/native-gate/gateway.py
git archive --format=tar HEAD -- "$fixture" "$gateway" prototypes/assertion_memory |
  docker run --rm -i --platform linux/amd64 --pull never --network none \
    --read-only --tmpfs /tmp --entrypoint /bin/sh "$BASE_IMAGE" -ec '
      mkdir /tmp/exact
      cd /tmp/exact
      tar -xf -
      PYTHONPATH=/tmp/exact:/tmp/exact/tools/assertion-memory-release/oci/coolify/bootstrap/manager/native-gate \
        python3 -B evals/assertion-memory/worker-cancellation/worker_cancel_witness.py
    '
```

Expected: the original native turn is ACKed but silent, survives beyond the
scaled former wall deadline, then SIGUSR1 closes the real external wire and
releases ownership. The canceled batch remains fenced for inspection, with its
raw receipt and without any facts; it is never blindly replayed. A new worker
publishes a separate next batch exactly once, its one thought carrying only
the new raw grounding, with exact original authors/source/positions. SIGTERM
after publication is only drain/exit for the second worker, not the cancellation
mechanism being tested. All turn content is scripted fixture data, not evidence
of model semantics.

This opt-in eval is outside the Manager/Base release components and release
packing manifest; it does not change signed bytes or trigger Manager runtime CI
by path. A future CI hook can be reviewed separately.
