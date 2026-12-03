import copy
from pathlib import Path
import unittest
from unittest.mock import patch

from shopping_acceptance import RUBRIC, batch_observation, evidence_for, grade_live, structure
from snapshot_semantics import evaluate_checks


class ShoppingAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.groups = [
            {"batch_id": f"batch-{n}", "messages": [{"role": "user"}, {"role": "assistant"}]}
            for n in range(3)
        ]
        self.observed = []
        for n, group in enumerate(self.groups):
            receipt = {"receipts": [{"event": {"id": f"event-{n}-{m}"}} for m in range(2)]}
            self.observed.append(batch_observation(
                group, receipt, receipt, ("completed", "completed"), ("completed", None)))
        self.rows = [
            {"id": "trip", "version": 2, "text": "Один USB-C 1 м куплен за 760 ₽, второй не нужен.",
             "bases": [{"event_id": "event-1-0"}]},
            {"id": "home", "version": 3, "text": "Черный USB-C 2 м до 1500 ₽ не куплен; доставка необязательна.",
             "bases": [{"event_id": "event-2-0"}]},
        ]

    def test_full_native_receipts(self):
        result = structure(self.groups, self.observed)
        self.assertEqual(result, {"structured": "PASS", "total_events": 6,
                                 "user_event_ids": ["event-0-0", "event-1-0", "event-2-0"]})

    def test_full_order_not_assumed(self):
        for obs in [self.observed[:-1], list(reversed(self.observed))]:
            with self.subTest(obs=obs), self.assertRaises(ValueError):
                structure(self.groups, obs)

    def test_duplicate_native_delivery_and_mutated_replay_are_rejected(self):
        for field, ids in [("initial_event_ids", ["event-0-0", "event-1-1"]),
                           ("replay_event_ids", ["event-1-1", "event-1-0"])]:
            obs = copy.deepcopy(self.observed)
            obs[1][field] = ids
            with self.subTest(field=field), self.assertRaises(ValueError):
                structure(self.groups, obs)

    def test_partial_atomic_write_is_rejected(self):
        for field, value in [("member_status", ["completed", "failed"]),
                             ("native_status", ["failed", "batch_ModelError"])]:
            obs = copy.deepcopy(self.observed)
            obs[-1][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                structure(self.groups, obs)

    def test_complete_roster_with_versions_is_sent_to_independent_grader(self):
        checks = structure(self.groups, self.observed)
        with patch("shopping_acceptance.grade", return_value="FAIL") as reviewer:
            self.assertEqual(grade_live(self.rows, checks, *map(Path, ["work", "bin", "home", "catalog"])), "FAIL")
        criteria, evidence = reviewer.call_args.args[:2]
        self.assertEqual(criteria, RUBRIC)
        self.assertEqual(evidence["complete-current-roster"]["head_ids"], ["thought:trip@2", "thought:home@3"])
        self.assertEqual(evidence["thought:trip@2"]["bases"], [{"event_id": "event-1-0"}])

    def test_duplicate_roster_is_not_silently_deduplicated(self):
        with self.assertRaises(ValueError):
            evidence_for(self.rows + [self.rows[0]], structure(self.groups, self.observed))

    def test_wrong_semantics_cannot_pass_only_by_structural_success(self):
        ids = set(evidence_for(self.rows, structure(self.groups, self.observed)))
        verdict = {"checks": [{"id": criterion["id"], "status": "PASS", "reason": "correct",
                               "evidence": ["complete-current-roster"]} for criterion in RUBRIC]}
        verdict["checks"][0].update(status="FAIL", reason="trip buy applied to home list")
        self.assertEqual(evaluate_checks(verdict, RUBRIC, ids), "FAIL")
        verdict["checks"].pop()
        with self.assertRaises(ValueError):
            evaluate_checks(verdict, RUBRIC, ids)


if __name__ == "__main__":
    unittest.main()
