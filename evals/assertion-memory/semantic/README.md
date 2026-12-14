# Portable eval harness + Craft Base

The portable harness only depends on Python's standard library. A different
project supplies a case set, a system adapter taking only the case input, and
named code/model graders returning Check records. It does not import Craft,
access a database, assume a provider, or pass expected answers to the system
under test. Keep scorer rubric and fixture versions pinned with the report.

This repository's Craft adapter exercises two ordinary components:
- utterance/context to independently verified extracted drafts with actual
  source provenance, via FrozenSingleSource and a disposable synthetic database;
- finalized thought to questions, with the same production follow-up cycle.

Code checks exact quote presence, source identity, counts and typed calendar
fields, without requiring a particular wording. In a new isolated session an
LLM judge sees the original input, rubric and final artifact, not generator
history, implementation verdict, case label or calibration answer. It returns
one PASS/FAIL, evidence indices and a short explanation for each criterion.
For now both use the admitted GPT-6.2-Sol runtime but separate sessions; the
portable judge adapter can be replaced independently. Human-reviewed reference
labels should be added before setting a deployment threshold. Initial
calibration fixtures are author-labelled, not independently human-validated.

```sh
python3 -m unittest discover -s evals/assertion-memory/semantic -v
PYTHONPATH=. python3 evals/assertion-memory/semantic/craft_components.py --validate-fixtures
```

No model is called in either preflight. For live runs, run from the repo root
with the already-approved test profile and official executable/catalog:

```sh
PYTHONPATH=. python3 evals/assertion-memory/semantic/craft_components.py \
  --codex "$TEST_CODEX_BIN" --approved-clean-codex-home "$TEST_CODEX_HOME" \
  --stock-catalog "$TEST_CODEX_CATALOG" --calibrate --repeat 3 > calibration.jsonl
PYTHONPATH=. python3 evals/assertion-memory/semantic/craft_components.py \
  --codex "$TEST_CODEX_BIN" --approved-clean-codex-home "$TEST_CODEX_HOME" \
  --stock-catalog "$TEST_CODEX_CATALOG" --component followup --repeat 3 > followups.jsonl
```

Select a single regression with `--case`. A completed rubric is PASS only if
all checks pass. FAIL is not retried as a success attempt; provider or malformed
judge ERROR is reported separately and does not inflate the completed-trial
rate. A nonzero exit status includes either FAIL or ERROR. Reports retain
individual checks and final artifacts; only synthetic fixtures belong here.
Before a fix: record a reproducible FAIL. After a fix: compare repeated trials
on the same fixture/profile. Run the full E2E suite at release boundaries.
The initial component adapter does not replace the live queue/Graph E2E runner.

Design references:
[OpenAI evaluation best practices](https://developers.openai.com/api/docs/guides/evaluation-best-practices),
[Anthropic agent evaluations](https://www.anthropic.com/research/demystifying-evals-for-ai-agents).
