from types import SimpleNamespace

from prototypes.assertion_memory.thought_engine import ThoughtEngine
from prototypes.assertion_memory.thought_selection import ThoughtSelection


def test_versioned_answer_remains_fresh_without_disclosing_predecessor():
    old = SimpleNamespace(id="answer", version=1, bases=[])
    anchor = {"thought_id": "answer", "version": 1}
    head = SimpleNamespace(id="answer", version=2, bases=[anchor])
    selection = object.__new__(ThoughtSelection)
    selection.agent_bound = True
    selection._capture_versions = {("answer", 2)}
    selection._selected = {"answer": head}
    selection._nodes = {("answer", 1): old, ("answer", 2): head}

    assert selection.get("answer", 1) is None
    assert selection._historical_self_for_freshness(head, {"thought_id": "other", "version": 1}) is None
    assert selection._historical_self_for_freshness(head, {"thought_id": "answer", "version": 0}) is None
    assert ThoughtEngine._fresh(SimpleNamespace(thoughts=selection), head)
    del selection._nodes[("answer", 1)]
    assert not ThoughtEngine._fresh(SimpleNamespace(thoughts=selection), head)
