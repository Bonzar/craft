"""Regression for preserving pre-commit selection during ordered replay."""
import unittest
from dataclasses import dataclass
from types import SimpleNamespace as NS

from atomic_batch_native_trial import _for_publication


@dataclass(frozen=True)
class Plan:
    research: object
    expected: int

    def commit(self):
        s = self.research.engine.thoughts
        assert self.research.selection is s
        assert self.research.engine.store is s.store
        assert s._selected["t"] == s._nodes[("t", self.expected)]
        assert s._observed_heads["t"] == self.expected
        assert s.thoughts["t"] == self.expected
        v = self.expected + 1
        s._selected["t"] = s._observed_heads["t"] = s.thoughts["t"] = v
        s._nodes[("t", v)] = v
        return v


def projected_plan(version, projected_heads):
    store = object()
    selection = NS(thoughts=projected_heads, store=store,
                   _selected={"t": version}, _observed_heads={"t": version},
                   _nodes={("t", version): version})
    engine = NS(thoughts=selection, store=store)
    return Plan(NS(engine=engine, selection=selection), version)


class OrderedPublicationTest(unittest.TestCase):
    def test_each_step_replays_against_its_exact_precommit_head(self):
        projected_heads = {"t": 1}
        live_engine = NS(thoughts={"t": 1}, store=object())
        steps = []
        for version in (1, 2):
            plan = projected_plan(version, projected_heads)
            replay = _for_publication(plan, live_engine)
            value = plan.commit()
            self.assertEqual(replay.research.selection._observed_heads["t"], version)
            self.assertIsNot(plan.research.selection, replay.research.selection)
            self.assertIsNot(plan.research.engine, replay.research.engine)
            self.assertIsNot(plan.research.selection.store, live_engine.store)
            steps.append((replay, value))
        self.assertEqual(live_engine.thoughts, {"t": 1})
        self.assertEqual([replay.commit() for replay, _ in steps], [v for _, v in steps])
        self.assertEqual(live_engine.thoughts, {"t": 3})

    def test_external_head_change_still_rejects_replay(self):
        live_engine = NS(thoughts={"t": 1}, store=object())
        plan = projected_plan(1, {"t": 1})
        replay = _for_publication(plan, live_engine)
        plan.commit()
        live_engine.thoughts["t"] = 2
        with self.assertRaises(AssertionError):
            replay.commit()
        self.assertEqual(live_engine.thoughts, {"t": 2})


if __name__ == "__main__":
    unittest.main()
