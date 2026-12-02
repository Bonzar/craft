import unittest
from pathlib import Path
from portable_harness import Check, judge_request, load_cases, parse_judgment, run_trial, summary
from craft_components import actual_code_checks


class EvalHarnessTest(unittest.TestCase):
    def setUp(self):
        self.case={'id':'other-project','input':{'data':'a'}, 'criteria':[
            {'id':'a','kind':'required','description':'preserve A'},
            {'id':'b','kind':'forbidden','description':'do not invent B'}]}
        self.output={'items':[{'text':'a'}]}

    def test_no_answer_leak_and_criteria_combination(self):
        def observed(inputs):
            self.assertEqual(inputs,{'data':'a'})
            return self.output
        def grade(case,output):
            return [Check('code','exact_id',True),Check('code','missing_edge',False)]
        result=run_trial(self.case,1,observed,[('code',grade)],retries=1)
        self.assertEqual((result['status'], result['attempts']),('FAIL',1))

    def test_infrastructure_error_has_separate_denominator(self):
        def timeout(_): raise TimeoutError('private value')
        aborted=run_trial(self.case,1,timeout,[('code',lambda *_:[])],retries=1)
        self.assertEqual(aborted['attempts'],2)
        self.assertNotIn('private',str(aborted))
        self.assertEqual(summary([aborted,{'case':'c','status':'PASS'}])['pass_rate_completed'],1)

    def test_judge_rejects_incomplete_and_bad_evidence(self):
        good={'id':'a','passed':True,'evidence':[0],'reason':'matches'}
        forbidden={'id':'b','passed':True,'evidence':[],'reason':'absent'}
        self.assertEqual(len(parse_judgment(self.case,self.output,{'checks':[good,forbidden]})),2)
        for broken in ([good],[dict(good,evidence=[9]),forbidden],[good,good]):
            with self.assertRaises(ValueError):
                parse_judgment(self.case,self.output,{'checks':broken})

    def test_calibration_label_is_not_in_judge_request(self):
        c=dict(self.case,calibration=[{'internal':'must never leak'}])
        self.assertNotIn('calibration',judge_request(c,self.output))

    def test_fixed_fixture_count_and_calibration_polarity(self):
        cases=load_cases(Path(__file__).with_name('cases.json'))
        self.assertEqual(len(cases),12)
        v=[val for c in cases for val in c.get('calibration',[])]
        self.assertEqual(len(v),8)
        self.assertTrue(any(all(x['expected'].values()) for x in v))
        self.assertTrue(any(not any(x['expected'].values()) for x in v))

    def test_code_checks_typed_date_grounding_without_wording_match(self):
        c={'input':{'component':'extract'},'fields':{'event_date':'2026-12-01','no_exact_time':True}}
        actual={'items':[{'text':'Изменили помол.', 'has_current_basis':True,
                          'event_time':{'date':'2026-12-01','time':None}}]}
        self.assertTrue(all(x.passed for x in actual_code_checks(c,actual)))
        actual['items'][0]['event_time']['date']='2026-12-02'
        self.assertFalse(dict((x.name,x.passed) for x in actual_code_checks(c,actual))['event_date'])

if __name__=='__main__':
    unittest.main()
