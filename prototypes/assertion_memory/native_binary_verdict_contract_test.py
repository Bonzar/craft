"""Strict provider shape and private runtime validation agree on a binary decision."""
import logging
from unittest import TestCase
from jsonschema import Draft202012Validator

from .native_assertion_check import (ADVISORY_CODES,VerdictContractError,
                                      decode_verdict,effective_verdict,verdict_schema)
from . import native_assertion_check_wire_test as wire_fixture
from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_craft_runner import NativeSession
from .storage import MemoryStore
from unittest.mock import patch
import json

OLD={'type':'object','properties':{
    'yes':{'type':'boolean'},'reason':{'anyOf':[{'type':'string','enum':list(ADVISORY_CODES)},
                                               {'type':'null'}]},'hint':{'type':['string','null']}},
    'required':['yes','reason','hint'],'additionalProperties':False}
READY={'ready_to_write':True,'category':'ready'}
BLOCKED={'ready_to_write':False,'category':'assertion_cause_unavailable'}


class BinaryVerdictContract(TestCase):
    def test_old_shape_admitted_conflicting_fields_and_new_shape_does_not(self):
        old=Draft202012Validator(OLD)
        self.assertTrue(old.is_valid({'yes':True,'reason':'unresolved','hint':'Actionable'}))
        self.assertTrue(old.is_valid({'yes':False,'reason':None,'hint':None}))
        for report in (READY,BLOCKED):
            schema=verdict_schema(report)
            Draft202012Validator.check_schema(schema)
            self.assertNotIn('anyOf',schema)
        new=Draft202012Validator(verdict_schema(READY))
        for body in ({'decision':'yes','reason':'unresolved','hint':'Actionable'},
                     {'decision':'no','reason':None,'hint':None},
                     {'decision':'no','reason':'unsupported'},
                     {'decision':'no','reason':'unknown','hint':None},
                     {'decision':'different','reason':'unsupported','hint':None}):
            packed={'verdict':body}
            self.assertFalse(new.is_valid(packed),body)
            with self.assertRaises(VerdictContractError):
                decode_verdict(packed)
        self.assertTrue(new.is_valid({'verdict':{'decision':'yes'}}))

    def test_no_always_explains_category_and_stale_or_blocked_cannot_accept_yes(self):
        blocked=Draft202012Validator(verdict_schema(BLOCKED))
        yes={'verdict':{'decision':'yes'}}
        self.assertFalse(blocked.is_valid(yes))
        for reason in ADVISORY_CODES:
            for hint in (None,'Use the original verified span.'):
                no={'verdict':dict(decision='no',reason=reason,hint=hint)}
                self.assertTrue(blocked.is_valid(no))
                self.assertEqual(decode_verdict(no),(False,reason,hint))
        self.assertTrue(effective_verdict(b'a'*32,b'a'*32,READY,yes))
        self.assertFalse(effective_verdict(b'a'*32,b'b'*32,READY,yes))
        self.assertFalse(effective_verdict(b'a'*32,b'a'*32,BLOCKED,yes))

    def test_native_reviewer_rejects_conflicting_yes_with_bounded_diagnostic(self):
        with MemoryStore(':memory:') as db:
            svc,prior,research=wire_fixture.AssertionOptionalWireTest().prepared(db)
            pins=research.envelope()
            class MalformedYes(wire_fixture.Peer):
                def events(self):
                    raw={'verdict':{'decision':'yes','reason':'unresolved','hint':'PRIVATE_SENTINEL'}}
                    yield 'turn/completed',{'threadId':'reviewer-fixture',
                        'turn':{'id':'turn-fixture','status':'completed','items':[{
                            'id':'item','type':'agentMessage','phase':'final_answer',
                            'text':json.dumps(raw)}]}}
            peer=MalformedYes()
            stats=dict(operations=[],turn_ids={'reviewer-fixture':[]},tool_results=[])
            session=NativeSession(peer,'reviewer-fixture',stats,'reviewer',external=True)
            cycle=FrozenApplicationCycle(None,None)
            cycle._envelope=pins
            with (patch.object(cycle,'_review_session',return_value=session),
                  self.assertLogs('prototypes.assertion_memory.native_assertion_check',logging.WARNING) as logs):
                with self.assertRaises(VerdictContractError) as caught:
                    cycle._check_frozen_assertion(pins,research,dict(action='repeat',candidate=1,causes=[0]))
            self.assertEqual((caught.exception.field,caught.exception.category),('verdict','yes_fields'))
            self.assertIn('field=verdict category=yes_fields',' '.join(logs.output))
            self.assertNotIn('PRIVATE_SENTINEL',' '.join(logs.output))
            self.assertEqual(svc.thoughts.list_thoughts()[0],prior)

    def test_advisory_length_and_printability_remain_bounded_runtime(self):
        for hint,category in [('x'*241,'over_limit'),('\nsecret','not_printable_text'),(42,'expected_string_or_null')]:
            with self.assertRaises(VerdictContractError) as caught:
                decode_verdict({'verdict':dict(decision='no',reason='unresolved',hint=hint)})
            self.assertEqual((caught.exception.field,caught.exception.category),('hint',category))
