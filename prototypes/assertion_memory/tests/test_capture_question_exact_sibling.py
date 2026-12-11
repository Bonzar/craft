from types import SimpleNamespace

import pytest

from prototypes.assertion_memory.capture_question_research import QuestionResearch


@pytest.mark.parametrize("change, expected", [
    (None, True),
    ("extra prior support", True),
    ("other scope", False),
    ("other raw source", False),
    ("other exact version", False),
    ("other exact fragment", False),
    ("other question", True),       # Independently verified identical material, not label certainty.
    ("other question plus different grounds", False),
    ("other answer", False),
    ("not reviewed", False),
    ("stale", False),
    ("excluded", False),
])
def test_sibling_reuse_requires_exact_answer_and_all_reviewed_grounds(change, expected):
    question = "What is the shop?"
    text = "It is an art shop that also sells pastel paper."
    fact = {"thought_id": "fact", "version": 1, "meaning": "It sells pastel paper.",
            "span": {"start": 0, "end": 22}}
    raw = {"event_id": "current"}
    source = SimpleNamespace(id="fact", version=1, bases=[raw])
    stored = dict(fact, content_hash='added-at-publish')
    if change == "other exact version":
        stored["version"] = 2
    if change in {"other exact fragment", "other question plus different grounds"}:
        stored["span"] = {"start": 1, "end": 22}
    answer = SimpleNamespace(id="answer", version=2, origin={"kind": "inference"},
                             metadata={"verification": "pending" if change == "not reviewed" else "accepted"},
                             text="Other." if change == "other answer" else text,
                             bases=[stored] + ([{"event_id": "earlier"}] if change == "extra prior support" else []))
    selection = SimpleNamespace(
        capture_bound=change != "other scope",
        permits_capture_event=lambda key: key == "current",
        get=lambda *key: source if key == ("fact", 1) else None,
        list_thoughts=lambda: [answer],
    )
    engine = SimpleNamespace(thoughts=selection, _is_parallel_alternative=lambda row: False,
                             _fresh=lambda row: change != "stale",
                             question_texts=lambda row: ["Which shelf?"] if change in {"other question", "other question plus different grounds"} else [question])
    research = QuestionResearch(engine, question)
    selected = research.matching_sibling_answer(
        question, {"text": text}, [dict(fact, observed_head_version=1)],
        "different" if change == "other raw source" else "current",
        excluded=("answer",) if change == "excluded" else ())
    assert (selected is answer) is expected
