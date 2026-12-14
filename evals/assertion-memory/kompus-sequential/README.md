# Sequential exact Corpus QA: «Компус»

`kompus.txt` is the exact ten accepted synthetic inputs in original
position order. Only UTF-8 text plus LF separators is preserved. The
original payload SHA-256 is
`41465d567e9732b7c7f2e490c1f2fc0b7783cee8d0fc75e300570057603e09dc`;
this text-only fixture SHA-256 is
`7fb4eca6895302f7fccb407812f350c40df0a7b9cbe2da847baad48060167037`.
The runtime IDs in the script are new test identities, never shared with
the original TEST run.

Verify corpus integrity without running a model:

    python3 evals/assertion-memory/kompus-sequential/run.py --check-fixture

Run against a checkout or exact Base application build using an existing
authorized Codex model environment:

    python3 evals/assertion-memory/kompus-sequential/run.py --repo <checkout> --model <authorized-model> --case kompus
    python3 evals/assertion-memory/kompus-sequential/run.py --repo <checkout> --model <authorized-model> --case kompus-continuation
    python3 evals/assertion-memory/kompus-sequential/run.py --repo <checkout> --model <authorized-model> --case progression

No live host, data, local SQLite path, service tokens, or database imports
are needed. Each turn uses the actual Base capture interface and waits for
the normal source and maintenance worker to settle before accepting the
next input. No exact batch or saved output is supplied. Both databases
are made inside an OS temporary directory and removed by the harness.
Outputs are aggregate counts and narrowly scoped assertion failures.
Run with the checkout's normal authorized provider environment, not a new
login. The integrity check is not a model evaluation.

Historical ordinary Base 9.0.0 TEST evidence (23 thoughts and 32 scoped
edges) is not an oracle: counts and generated wording vary. The harness
asserts terminal intake, exact upstream replay, supported facts, rejection
of warehouse inferences, and sound graph endpoints. The separate
progression records useful unknown, partial, and full states of the same
question and requires immutable versions and homonym scope isolation.
A Base 9.0.0 regression failure for a desired capability must be reported
as RED, not skipped or simulated as success. Private operational credential
values are never unauthenticated fixture inputs.

`facet-candidates.json` is independent input for the retrieval seam.
The expected one final review of every ranked occurrence is a behavioral contract,
not an assertion that a semantic search model ranks all independently
grounded records identically. The fixture is not yet driven by `run.py`;
a runtime trace/controlled retrieval adapter must expose exact candidates
and facet calls before asserting it. Repeat appearances on distinct facets
remain distinct occurrences, even if identical immutable ID/version payload
is represented once; only final verification decides semantic dedup.
Do not pass using made-up final
thought rows or candidate ranking text alone.

The same-corpus continuation uses the original ten unchanged. It reads
current published question-bearing thoughts directly, chooses one fixed
continuation only for one unambiguous naturally persisted unknown with
exact fixture provenance, and otherwise reports RED before any extra
input. A matching extra turn must revise that exact answer head, retain
its prior text, and become a version-pinned documentary basis. Separate
raw-derived facts are allowed, but duplicate answers are not.
