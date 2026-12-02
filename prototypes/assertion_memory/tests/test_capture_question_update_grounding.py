from types import SimpleNamespace

import pytest

from prototypes.assertion_memory.capture_question_research import QuestionResearch


@pytest.mark.parametrize(
    "pin_version, source_event, permitted, kind, verification, same_id, expected",
    [
        (1, "new", True, "source_interpretation", "accepted", False, True),
        (2, "new", True, "source_interpretation", "accepted", False, False),
        (1, "old", True, "source_interpretation", "accepted", False, False),
        (1, "new", False, "source_interpretation", "accepted", False, False),
        (1, "new", True, "inference", "accepted", False, False),
        (1, "new", True, "source_interpretation", "pending", False, False),
        (1, "new", True, "source_interpretation", "accepted", True, False),
    ],
)
def test_question_update_grounding_is_exact_and_independent(
    pin_version, source_event, permitted, kind, verification, same_id, expected,
):
    source = SimpleNamespace(
        id="folders", version=1, origin={"kind": kind},
        metadata={"verification": verification},
        bases=[{"event_id": source_event, "span": {"start": 0, "end": 5}, "meaning": "shelf"}],
    )
    selection = SimpleNamespace(
        get=lambda *pin: source,
        permits_capture_event=lambda event: permitted and event == "new",
    )
    research = QuestionResearch(SimpleNamespace(thoughts=selection), "What is Kompus?")
    old = SimpleNamespace(id="folders" if same_id else "kompus", version=1)
    pin = {"thought_id": source.id, "version": pin_version}
    assert research.has_question_update_source([pin], "new", old) is expected
