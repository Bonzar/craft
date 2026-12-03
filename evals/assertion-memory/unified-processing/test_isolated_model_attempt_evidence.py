import json
from pathlib import Path
from types import SimpleNamespace as NS
import unittest

import isolated_model_attempt_evidence as evidence

fixture=Path(__file__).with_name("autocapture-dialogues.json")


class ModelAttemptEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.session,self.batches=evidence._case(fixture,"code-development")
        self.rows=[(f"event-{i:016x}",self.session,self.session,text)
                   for i,text in enumerate(self.batches[0],1)]
        self.members=[row[0] for row in self.rows]
        self.key="a"*64
        self.lines=[]
        self.context={"session":self.session,"batch_id":self.key,"batch_attempt":2,
                      "number":1,"members":self.members}
        self.log=evidence.Attempt(self.context,self.lines.append,lambda text:text.replace("sk-secret","[redacted]"))

    def fetch(self):
        return [json.loads(line) for line in self.lines]

    def test_exact_first_draft_reviewer_rejection_repair_and_final_one_attempt(self):
        self.log.write("batch_open")
        digest="b"*64
        token=evidence._CYCLE.set(3)
        try:
            self.log.model("generator","construct",{"thoughts":[{"text":"initial overstated claim",
                "support_fragments":[2]}],"snapshot":{"raw":"DO NOT COPY"}},digest)
            self.log.model("reviewer","verify",{"accepted":[],"objections":[{"slot":0,"option":1,
                "reason":"unsupported_claim","repair_hint":"Only a local test was observed."}]},digest)
            self.log.model("generator","repair",{"0":{"text":"local test observed",
                "support_fragments":[1]}},digest)
            self.log.model("reviewer","verify",{"accepted":[0],"objections":[]},digest)
            self.log.reviewed("reviewed",[({"text":"local test observed"},[{"event_id":self.members[0]}])],digest)
        finally:
            evidence._CYCLE.reset(token)
        self.log.reviewed("prepared",[({"text":"local test observed"},[{"event_id":self.members[0]}])],
                          event_id=self.members[-1])
        self.log.write("batch_returned")
        rows=self.fetch()
        self.assertEqual([(r["batch_id"],r["batch_attempt"]) for r in rows],[(self.key,2)]*8)
        self.assertEqual([r["seq"] for r in rows],list(range(1,9)))
        self.assertEqual(rows[1]["output"]["thoughts"][0]["text"],"initial overstated claim")
        self.assertEqual(rows[2]["output"]["objections"][0]["repair_hint"],"Only a local test was observed.")
        self.assertEqual(rows[3]["output"]["0"]["text"],"local test observed")
        self.assertEqual(rows[4]["output"]["accepted"],[0])
        self.assertEqual(rows[5]["drafts"][0]["basis"],[{"event_id":self.members[0]}])
        self.assertEqual(rows[6]["event_id"],self.members[-1])
        self.assertEqual([r["cycle"] for r in rows[1:6]],[3]*5)
        self.assertNotIn(b"DO NOT COPY",b"".join(self.lines))

    def test_fixture_admission_rejects_altered_foreign_or_noncontiguous(self):
        self.assertEqual(evidence._admitted(self.rows,self.members,self.session,self.batches),1)
        self.assertIsNone(evidence._admitted(self.rows,self.members[::-1],self.session,self.batches))
        changed=self.rows+[("event-"+"9"*16,"normal-user","other","private")]
        self.assertIsNone(evidence._admitted(changed,self.members,self.session,self.batches))
        self.assertIsNone(evidence._admitted(self.rows[:-1],self.members[:-1],self.session,self.batches))

    def test_text_is_sanitized_and_tool_or_secret_fields_are_not_logged(self):
        self.log.model("reviewer","verify",{"objections":[{"slot":0,"option":0,"reason":"scope_mismatch",
            "repair_hint":"use sk-secret","cookie":"should never appear"}],
            "tools":[{"output":"should never appear"}]})
        self.log.model("generator","repair",{"0":{"text":"INTERNAL_TEST_SENTINEL"},"1":{"text":"x"*2500}})
        self.log.reviewed("prepared",[({"text":"valid"},[{"event_id":"event-"+"f"*32}])])
        data=b"".join(self.lines)
        self.assertIn(b"[redacted]",data)
        for bad in (b"sk-secret",b"cookie",b"should never appear",b"INTERNAL_TEST_SENTINEL",b"x"*100):
            self.assertNotIn(bad,data)
        self.assertEqual(self.fetch()[-1]["drafts"][0]["basis"],[])
