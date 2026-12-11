"""Characterize legacy source question metadata without treating it as answer proof."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase

from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_source_envelope import FrozenSourceEnvelope


class SourceQuestionAuthority(TestCase):
    def test_source_reviewer_receives_question_label_but_has_no_answer_authority_contract(self):
        source='The lamp uses a 7-watt bulb.'
        question='What powers the lamp?'
        envelope=FrozenSourceEnvelope.bind('synthetic-test',[
            ('source',[{'role':'source','fragments':[{'option':0,'text':source}]}])])
        requests=[]
        def review(request,**_):
            requests.append(request)
            return {'accepted':[0],'objections':[]}
        generator=SimpleNamespace()
        with FrozenApplicationCycle(lambda:nullcontext(generator),
                                    lambda:nullcontext(SimpleNamespace(turn=review))) as cycle:
            cycle._envelope=envelope
            self.assertEqual(cycle.verify(envelope,[(0,{'text':source,'question':question,
                                            'support_fragments':[0]})],allow_non_durable=True),[])
        [review]=requests
        self.assertEqual(review['offered'][0][1]['question'],question)
        self.assertNotIn('question',review)
        self.assertNotIn('requires_answer_coverage',review)
        self.assertNotIn('answer_coverage',review['response'])
        self.assertEqual(review['offered'][0][1]['support_fragments'],[0])
