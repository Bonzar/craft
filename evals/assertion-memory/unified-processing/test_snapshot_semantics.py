import unittest
from snapshot_semantics import SCHEMA, evaluate_checks, prepare_contract


class SemanticJudgeContract(unittest.TestCase):
    def test_ids_are_closed_over_current_fixture(self):
        ids, schema = prepare_contract([{'id':'current'}], {'search-result': {}})
        self.assertEqual({'E001': 'search-result'}, ids)
        props = schema['properties']['checks']['items']['properties']
        self.assertEqual(['current'], props['id']['enum'])
        self.assertEqual(['E001'], props['evidence']['items']['enum'])
        self.assertNotIn('enum', SCHEMA['properties']['checks']['items']['properties']['id'])

    def test_invalid_nested_reference_cannot_be_a_pass(self):
        rubric = [{'id':'current'}]
        result = {'checks':[{'id':'current','status':'PASS','reason':'found','evidence':['thought-xyz']}]}
        with self.assertRaisesRegex(ValueError, 'invalid graded criterion'):
            evaluate_checks(result, rubric, {'E001'})
        result['checks'][0]['evidence'] = ['E001']
        self.assertEqual('PASS', evaluate_checks(result, rubric, {'E001'}))

    def test_valid_semantic_fail_is_not_hidden(self):
        result = {'checks':[{'id':'check','status':'FAIL','reason':'outdated answer','evidence':['E001']}]}
        self.assertEqual('FAIL', evaluate_checks(result,[{'id':'check'}],{'E001'}))
