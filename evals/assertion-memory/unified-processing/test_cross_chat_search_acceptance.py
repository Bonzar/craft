import unittest
from copy import deepcopy
from cross_chat_search_acceptance import structure


class SearchStructureTests(unittest.TestCase):
    def setUp(self):
        self.heads = {'plan':2, 'studio':1}
        self.before = {'plan':1, 'studio':1}
        self.result = {'scope':None, 'session_id':None, 'matches':[
            {'thought_id':'plan','version':2}, {'thought_id':'studio','version':1}]}
        self.receipt = {'query_state':'completed','answer_accepted':True,
                        'answer_payload_complete':True,'answer':'наблюдаемый ответ',
                        'raw_basis_ids':['cancel']}
        self.history = deepcopy(self.receipt)
        self.archived = [{'id':'plan','version':1}]

    def check(self):
        return structure(self.result,self.heads,self.before,self.receipt,self.history,self.archived,'cancel')

    def test_pass(self):
        self.assertEqual([], self.check())

    def test_stale(self):
        self.result['matches'][0]['version'] = 1
        self.assertIn('search_contains_noncurrent_version', self.check())

    def test_duplicate(self):
        self.result['matches'].append(self.result['matches'][0])
        self.assertIn('duplicate_search_identity', self.check())

    def test_current_sources(self):
        self.receipt['raw_basis_ids'] = ['old-plan']
        self.assertIn('current_answer_missing_cancellation_basis', self.check())

    def test_empty_or_filtered_results(self):
        self.result['session_id'] = 'source chat'
        self.assertIn('missing_unfiltered_search', self.check())

    def test_missing_history(self):
        self.archived.clear()
        self.history['answer_accepted'] = False
        self.assertEqual(['history_answer_not_complete','missing_archived_version_of_current_result'], self.check())
