import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace as NS, ModuleType
import unittest
from unittest.mock import patch

import parus_stage_probe as probe


class ProbeSmoke(unittest.TestCase):
    def setUp(self):
        self.groups=probe._fixture(Path(__file__).with_name("autocapture-dialogues.json"))
        self.rows=[]
        for i,text in enumerate([t for group in self.groups[:2] for t in group]):
            self.rows.append((f"event-{i+1:016x}",probe._SESSION,probe._SESSION,text))
        self.members=tuple(row[0] for row in self.rows[-2:])

    def test_exact_group_cohort_gate_and_diagnostic_shape(self):
        context=probe._scope(self.rows,self.members,self.groups)
        self.assertEqual(context["batch"],2)
        catalog=NS(fragments=[NS(option=1,record_index=0),NS(option=2,record_index=1)],bases=[
            {"event_id":self.members[-1],"meaning":"raw proof never logged"},
            {"event_id":"event-ffffffffffffffff","meaning":"unadmitted proof"}])
        body={"thoughts":[{"text":"Tested without cache","support_fragments":[1,2]}],
              "private_wrapper":"do not log"}
        drafts=probe._construct_rows(body,catalog,context["known"])
        out=io.StringIO()
        with redirect_stdout(out):
            probe._emit("construct",context,drafts)
        evidence=json.loads(out.getvalue())
        self.assertEqual(evidence["drafts"],[{"text":"Tested without cache",
                                     "grounds":[{"event_id":self.members[-1]}]}])
        self.assertNotIn("raw proof",out.getvalue())
        self.assertNotIn("private_wrapper",out.getvalue())

    def test_foreign_data_private_tool_and_unstable_members_are_refused(self):
        changed=list(self.rows)
        old=changed[-1]
        for row in ((old[0],"foreign",old[2],old[3]),(old[0],old[1],old[2],"INTERNAL_TEST_SENTINEL")):
            changed[-1]=row
            self.assertIsNone(probe._scope(changed,self.members,self.groups))
        self.assertIsNone(probe._scope(self.rows,self.members[::-1],self.groups))
        self.assertIsNone(probe._scope(self.rows[:-1],self.members,self.groups))

    def test_install_wraps_entrypoint_shapes_in_order(self):
        ev=[NS(id=key,session_id=probe._SESSION) for key in self.members]
        catalog=NS(fragments=[NS(option=1,record_index=0)],bases=[{"event_id":ev[-1].id}])
        bases=[{"event_id":ev[-1].id}]
        query=ModuleType("prototypes.assertion_memory.capture_question_research")
        query.prepare_assertion=lambda *_:NS(reused=None,target=None,verified=[({"text":"planned"},bases)])
        class Source:
            def extract_sources(self,events):
                return self.review(None,None,catalog,{"thoughts":[{"text":"draft","support_fragments":[1]}]},
                                   question=None,allow_non_durable=True)
            def review(self,*_,**kw):
                return [({"text":"covered"},bases)]
        class Worker:
            def _publish_source_window(self,claims):
                Source().extract_sources(ev)
                query.prepare_assertion(None,ev[-1])
        p=ModuleType("prototypes")
        pkg=ModuleType("prototypes.assertion_memory")
        pkg.capture_question_research=query
        files={p.__name__:p,pkg.__name__:pkg,query.__name__:query,
               pkg.__name__+".thought_processing":NS(TracedThoughtWorker=Worker),
               pkg.__name__+".frozen_single_source":NS(FrozenSingleSource=Source)}
        with patch.dict(sys.modules,files), patch.object(probe,"_enroll",return_value=probe._scope(
                self.rows,self.members,self.groups)), redirect_stdout(io.StringIO()) as output:
            probe.install(Path(__file__).with_name("autocapture-dialogues.json"))
            Worker()._publish_source_window(None)
        rows=[json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([row["stage"] for row in rows],
                         ["construct","after_source_coverage","after_prepare_assertion"])
        self.assertEqual([row["drafts"][0]["text"] for row in rows],["draft","covered","planned"])
