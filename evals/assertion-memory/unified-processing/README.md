# Unified processing: exact 10+1 acceptance

The fixture is the exact 11-message synthetic Kompus evaluation. The first ten
messages are in `kompus.txt`; the fixed eleventh message is in `input-11.txt`.
`manifest.json` is the original handoff manifest. Its historical code hashes
are provenance, not the expected SHA of the checkout under test.

From the repository root:

```sh
python3 evals/assertion-memory/unified-processing/run.py --check-fixture
python3 evals/assertion-memory/unified-processing/run.py
```

The first command validates the corpus and does not invoke a model or create a
database. The second uses the ordinary source supervisor and hosted query queue
with production `configured_capture_cycle`, stock GPT-6.2-Sol App Server, and a
fresh disposable SQLite database. A supported existing environment must already
supply `ASSERTION_CAPTURE_APP_SERVER_BIN`,
`ASSERTION_CAPTURE_APP_SERVER_CATALOG`, the approved `CODEX_HOME` and its
usual release hook trust where applicable. Do not copy a profile or use a
substitute model. The runner does not accept any database path or deploy to a
live environment. It processes one input and drains source, questions and
maintenance before sending the next input.

Only a `stage: pass` record means acceptance:

- After turn ten there is one naturally generated and published A4-arrival
  unknown with provenance back to the first utterance. No answer is seeded.
- After the exact continuation, the same ID is at version 2, v1 is retained
  unchanged, v2 cites the continuation, and there is no duplicate current answer.
- Current automatic-question lineage is visible through the ordinary graph read
  path, including the edge from the exact prior unknown to an extracted thought
  supported by the first utterance. A database row the graph does not expose is
  not counted.
- The final visible graph must have one connected component of current thoughts
  from this run. Real thought-to-thought links are traversable both ways. Raw
  utterances, shared session membership and historical versions cannot bridge
  separate groups. Failing output lists component sizes and representative
  thought IDs; a pass reports `connected_components: 1` and `linked_thought_pairs`.

Use `--first-turn-only` to diagnose transport and provider setup; it cannot
pass acceptance. If the stock setup is not available or a worker fails, the
runner returns nonzero and does not report any live test as a pass.

Harness-only checks (no model):

```sh
python3 -m unittest discover -s evals/assertion-memory/unified-processing -v
```

## Recovered source group after a Checker rejection

Run the focused synthetic regression from the repository root:

```sh
python3 -B -m unittest discover -s evals/assertion-memory/unified-processing -p test_recovered_source_group.py -v
```

The eval uses the stock batch worker, a disposable database and a scripted
native wire. An independent Checker rejects one of two recovered facts. Main
receives both drafts and the rejected slot, reason and hint. The worker requests
fresh independent verdicts for both facts before publishing. The negative
cases cover partial repair, loss of a supported fact, renewed rejection and
rollback during publication. The fixture checks the persisted facts and their
original source attribution. Use a separate live qualification for Sol.
