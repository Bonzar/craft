from types import SimpleNamespace

import pytest

from prototypes.assertion_memory.frozen_application_cycle import FrozenApplicationCycle
from prototypes.assertion_memory.frozen_single_source import FrozenSingleSource
from prototypes.assertion_memory.frozen_source_envelope import FrozenObjection, FrozenSourceEnvelope
from prototypes.assertion_memory.model import ModelError


@pytest.mark.parametrize("option", [0, 1])
def test_empty_utterance_draft_recovers_only_current_source(option):
    records = [{"role": "source", "text": "Pastel paper is now on the lower shelf."},
               {"role": "context", "text": "The shop sells watercolor brushes."}]
    envelope = FrozenSourceEnvelope.bind("test", [("current-turn", records)])
    catalog = SimpleNamespace(records=records, fragments=[
        SimpleNamespace(option=0, record_index=0), SimpleNamespace(option=1, record_index=1),
    ])
    draft = {"text": "Pastel paper is on the lower shelf.", "question": None,
             "support_fragments": [option]}
    cycle = FrozenApplicationCycle(None, None)
    cycle._envelope = envelope
    cycle._generator = cycle._broker = None
    calls = []
    def repair(_session, _broker, request):
        calls.append(request)
        return {"thoughts": [draft], "needs_detail": None}
    cycle._turn = repair
    cycle.verify = lambda current, offered: ()
    engine = SimpleNamespace(_emit=lambda *args, **kwargs: None,
                             _bind_constructed_drafts=lambda rows, *args, **kwargs: (rows,))
    adapter = FrozenSingleSource(engine, None)
    empty = {"thoughts": [], "needs_detail": None}
    if option == 0:
        assert adapter.review(cycle, envelope, catalog, empty) == [draft]
    else:
        with pytest.raises(ModelError, match="current source fragment"):
            adapter.review(cycle, envelope, catalog, empty)
    assert len(calls) == 1
    assert calls[0]["snapshot"]["slots"]["current-turn"] == records
    assert "recover every independent claim" in calls[0]["instruction"]


def test_empty_question_draft_stays_on_normal_structure_repair():
    records = [{"role": "source", "text": "Pastel paper is now on the lower shelf."}]
    envelope = FrozenSourceEnvelope.bind("test", [("capture-question", records)])
    catalog = SimpleNamespace(records=records, fragments=[SimpleNamespace(option=0, record_index=0)])
    cycle = FrozenApplicationCycle(None, None)
    cycle._envelope = envelope
    cycle._generator = cycle._broker = None
    calls = []
    def repair(_session, _broker, request):
        calls.append(request)
        return {"thoughts": [], "needs_detail": None}
    cycle._turn = repair
    engine = SimpleNamespace(_emit=lambda *args, **kwargs: None)
    with pytest.raises(ModelError, match="empty frozen source"):
        FrozenSingleSource(engine, None).review(
            cycle, envelope, catalog, {"thoughts": [], "needs_detail": None},
            question="Where is pastel paper?")
    assert len(calls) == 1
    assert "snapshot" not in calls[0]
    assert "Do not search, add claims or select different support" in calls[0]["instruction"]


def test_empty_after_utterance_coverage_is_success_without_publication():
    records = [{"role": "source", "text": "Did you change the grind setting?"},
               {"role": "context", "text": "The grind was coarse this evening."}]
    envelope = FrozenSourceEnvelope.bind("test", [("current-turn", records)])
    catalog = SimpleNamespace(records=records, fragments=[
        SimpleNamespace(option=0, record_index=0), SimpleNamespace(option=1, record_index=1),
    ])
    empty = {"thoughts": [], "needs_detail": None}
    calls = []
    def repair_structure(current, rejected, reason):
        assert current is envelope
        assert rejected == empty
        calls.append(reason)
        return empty
    def fail(*args, **kwargs):
        pytest.fail("A confirmed empty utterance must not verify or publish invented thoughts")
    engine = SimpleNamespace(_emit=lambda *args, **kwargs: None, _bind_constructed_drafts=fail)
    cycle = SimpleNamespace(repair_structure=repair_structure, verify=fail)
    assert FrozenSingleSource(engine, None).review(cycle, envelope, catalog, empty) == []
    assert calls == ["empty utterance draft requires current source coverage review"]


@pytest.mark.parametrize("include_fact", [False, True])
def test_review_can_drop_illustration_without_dropping_supported_fact(include_fact):
    records = [{"role": "source", "text":
                "Use fictional bookings as an example. I submitted the completed plans today."},
               {"role": "context", "text": "We are comparing data stores."}]
    envelope = FrozenSourceEnvelope.bind("test", [("current-turn", records)])
    catalog = SimpleNamespace(records=records, fragments=[
        SimpleNamespace(option=0, record_index=0),
        SimpleNamespace(option=1, record_index=0),
    ])
    example = {"text": "Fictional bookings will serve as an example.", "question": None,
               "support_fragments": [0]}
    fact = {"text": "The speaker submitted the completed plans.", "question": None,
            "support_fragments": [1]}
    drafts = [example, fact] if include_fact else [example]

    def verify(current, offered, **kwargs):
        assert current is envelope
        return [FrozenObjection(slot=0, option=0, reason="not_durable")]

    def bind(rows, *args, **kwargs):
        assert include_fact and rows == [fact]
        return (rows,)

    engine = SimpleNamespace(_emit=lambda *args, **kwargs: None, _bind_constructed_drafts=bind)
    adapter = FrozenSingleSource(engine, None)
    verifier = SimpleNamespace(verify=verify)
    model = {"thoughts": drafts, "needs_detail": None}
    assert adapter.review(verifier, envelope, catalog, model,
                          allow_non_durable=True) == ([fact] if include_fact else [])
    with pytest.raises(ModelError, match="unbound non-durable disposition"):
        adapter.review(verifier, envelope, catalog, model)
