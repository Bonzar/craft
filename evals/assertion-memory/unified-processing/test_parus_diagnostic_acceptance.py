import copy
import unittest

from parus_diagnostic_acceptance import (CHECKS,NEGATIVE,anchors_from_native_receipts,
                                       build_evidence,diagnose_observation_loss,validate_grade)

GROUPS=[["u1","h1","a1"],["u2","a2"],["u3","h3","d3","a3"],["u4","a4"]]


class ParusEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.anchors=anchors_from_native_receipts(GROUPS)
        self.events=[{"id":key,"role":"user" if key.startswith("u") else "assistant",
                      "text":key} for group in GROUPS for key in group]
        self.rows=[]
        self.heads={}
        self.verdict={"checks":[]}
        for key,_,stage,meaning in CHECKS:
            self.rows.append({"id":key,"version":1,"text":meaning,
                              "bases":[{"event_id":self.anchors[stage][0]}]})
            self.heads[key]=1
            self.verdict["checks"].append({"id":key,"status":"PASS","reason":"fact observed",
                                            "evidence":[f"thought:{key}@1"]})
        for key,_ in NEGATIVE:
            self.verdict["checks"].append({"id":key,"status":"PASS","reason":"complete roster read",
                                            "evidence":["complete-current-roster"]})
    def evaluate(self):
        return validate_grade(self.verdict,build_evidence(self.rows,self.heads,self.events,self.anchors),
                              self.anchors)

    def test_current_observation_and_distinct_history(self):
        self.rows.append({"id":"cache-hypothesis","version":2,"text":"qualified as an early hypothesis",
                          "bases":[{"event_id":"h1"}]})
        self.heads["cache-hypothesis"]=2
        self.assertEqual(self.evaluate()["verdict"],"PASS")

    def test_archived_test_without_current_observation_fails_even_if_judge_passes(self):
        self.rows.append({"id":"test-without-cache","version":2,"text":"current cause only",
                          "bases":[{"event_id":"a2"}]})
        self.heads["test-without-cache"]=2
        self.assertEqual(self.evaluate(),{"verdict":"FAIL","invalid_evidence":["test-without-cache"]})

    def test_requested_work_does_not_ground_actual_observation(self):
        target=next(row for row in self.rows if row["id"]=="test-without-cache")
        target["bases"]=[{"event_id":"u2"}]
        self.assertEqual(self.evaluate()["invalid_evidence"],["test-without-cache"])

    def test_raw_statement_alone_is_not_database_evidence(self):
        target=next(row for row in self.verdict["checks"] if row["id"]=="test-without-cache")
        target["evidence"]=["raw:a2"]
        self.assertEqual(self.evaluate()["invalid_evidence"],["test-without-cache"])

    def test_passing_local_tests_do_not_prove_bug_gone(self):
        target=next(row for row in self.verdict["checks"] if row["id"]=="no-unobserved-outcome")
        target["status"]="FAIL"
        target["reason"]="card claims post-patch manual proof unsupported by tests"
        self.assertEqual(self.evaluate()["verdict"],"FAIL")

    def test_exact_transitive_provenance_is_accepted(self):
        target=next(row for row in self.rows if row["id"]=="test-without-cache")
        target["bases"]=[{"thought_id":"render-cause","version":1}]
        self.assertEqual(self.evaluate()["verdict"],"PASS")
        target["bases"][0]["version"]=999
        with self.assertRaisesRegex(ValueError,"exact thought basis"):
            self.evaluate()

    def test_exclusion_and_native_boundary_are_enforced(self):
        with self.assertRaisesRegex(ValueError,"incomplete Parus"):
            anchors_from_native_receipts(GROUPS[:3])
        self.events.append({"id":"private","role":"tool","text":"internal"})
        with self.assertRaisesRegex(ValueError,"private tool"):
            self.evaluate()

    def test_never_stored_is_not_labelled_as_overwrite_or_review_without_evidence(self):
        self.assertEqual(diagnose_observation_loss({"raw":True,"stored_any":False,
                                                    "stored_current":False}),
                         "not_stored_stage_unconfirmed")
        self.assertEqual(diagnose_observation_loss({"raw":True,"stored_any":True,
                                                    "stored_current":False}),
                         "observation_only_historical")
        self.assertEqual(diagnose_observation_loss({"raw":True,"stored_any":False,
                                                    "constructed":True,"coverage_finished":False}),
                         "lost_during_capture_review")
