import json
from types import SimpleNamespace
import unittest

from prototypes.assertion_memory.frozen_application_cycle import FrozenApplicationCycle
from prototypes.assertion_memory.model import ModelError


class CompleteRevisionTest(unittest.TestCase):
    def run_cycle(self, output):
        cycle=FrozenApplicationCycle(None,None)
        cycle._envelope=SimpleNamespace(payload=json.dumps({}).encode())
        author,reviewer=object(),object()
        cycle._generator=author
        cycle._review_session=lambda:reviewer
        log=[]
        def turn(session,gate,request):
            log.append((session,request))
            return next(output)
        cycle._turn=turn
        return cycle,author,reviewer,log

    def test_independent_review_can_require_unchanged_morning_after_one_correction(self):
        prior={'text':'По утрам помол бывает нормальным, вечером крупным.', 'version':1, 'event_time':None}
        update={'text':'Вечерний случай был единичным.'}
        targeted='Помол утром был нормальным. Вечерний крупный помол был единичным случаем.'
        cycle,author,reviewer,log=self.run_cycle(iter([
            {'text':update['text'],'retain_previous_time':False},
            {'accepted':False,'feedback':'Потерялось наблюдение про нормальный утренний помол.'},
            {'text':targeted,'retain_previous_time':False},
            {'accepted':True,'feedback':''},
        ]))
        self.assertEqual(cycle.revise_assertion(cycle._envelope,prior,update,['Это был один случай.'])['text'],targeted)
        self.assertEqual([r for r,_ in log],[author,reviewer,author,reviewer])
        self.assertIn('утренний помол',log[2][1]['feedback'])
        self.assertEqual(log[0][1]['previous'],prior)
        self.assertEqual(log[1][1]['verified_update'],update)

    def test_retention_requires_existing_structured_time(self):
        known = {"date": "2026-12-02", "time": None}
        for previous_time, expected in [(None, False), (known, True)]:
            with self.subTest(previous_time=previous_time):
                cycle, _, _, log = self.run_cycle(iter([
                    {'text': 'Утром помол был нормальным.', 'retain_previous_time': True},
                    {'accepted': True, 'feedback': ''},
                ]))
                prior = {'text': 'Утром помол был нормальным.', 'event_time': previous_time}
                result = cycle.revise_assertion(cycle._envelope, prior, {}, ['Помол был нормальным.'])
                self.assertIs(result['retain_previous_time'], expected)
                self.assertIs(log[1][1]['candidate']['retain_previous_time'], expected)

    def test_rejected_rewrite_is_not_returned_for_publication(self):
        cycle,_,_,_=self.run_cycle(iter([
            {'text':'Факт A опущен.','retain_previous_time':False},
            {'accepted':False,'feedback':'Факт A не был изменён.'},
        ] * 2))
        with self.assertRaisesRegex(ModelError,'retain'):
            cycle.revise_assertion(cycle._envelope,{'text':'Факт A.'},{'text':'Факт Б.'},['Факт Б.'])

if __name__=='__main__':
    unittest.main()
