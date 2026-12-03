# Synthetic autocapture evaluation

From the repository root, validate that the committed dialogue fixtures enter
the native reader as expected (no model, no running Base):

    python evals/assertion-memory/unified-processing/autocapture_replay.py --preflight

Run the strict coding dialogue with a configured GPT-6.2-Sol test profile:

    python evals/assertion-memory/unified-processing/autocapture_base_live.py \
      --case code-development --binary "$SOL_TEST_BINARY" \
      --home "$SOL_TEST_HOME" --catalog "$SOL_TEST_CATALOG"

The runner uses a fresh temporary database and retains none of the working
Base data. It checks ordered batch receipts, idempotent resubmission, successful
source and downstream queue processing, exclusion of hidden tool text, and a
separate semantic grader. The full coding scenario requires passing both
processing and semantic checks. A partial run or another fixture marked
`semantic: not graded` is not a full scenario pass. Model and runtime must be
configured in the test profile; no tokens belong in the repository.

Queue waiting uses a stall limit based on completions, not a constant total
time budget. A called worker still has a process deadline, errors still fail
the run, and the final semantic check is unchanged. For the coding scenario,
the grader distinguishes a reported hypothesis, the observed result of a
controlled test, the confirmed cause, and claims about deployment or review.
