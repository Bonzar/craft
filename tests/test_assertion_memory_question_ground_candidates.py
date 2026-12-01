import unittest
from contextlib import nullcontext
from types import SimpleNamespace

from prototypes.assertion_memory.capture_question_research import QuestionResearch
from prototypes.assertion_memory.model import ModelError
from prototypes.assertion_memory.frozen_application_cycle import FrozenApplicationCycle


class GroundCandidateTests(unittest.TestCase):
    def test_seeds_sibling_version_but_not_parent_or_unadmitted_preview(self):
        def card(key, event, text, verification='accepted'):
            return SimpleNamespace(id=key, version=2, text=text,
                                   origin={'kind': 'source_interpretation', 'event_id': event},
                                   metadata={'verification': verification},
                                   bases=({'event_id': event},))

        parent = card('remaining', 'same', 'Four kits still need rulers.')
        sibling = card('kit-contents', 'same', 'Each kit includes one ruler.')
        not_verified = card('guess', 'same', 'Each kit needs two rulers.', 'pending')
        later = card('future', 'other', 'The rulers arrived later.')
        cards = {a.id: a for a in (parent, sibling, not_verified, later)}
        selection = SimpleNamespace(list_thoughts=lambda: list(cards.values()),
                                    permits_capture_event=lambda event: event == 'same',
                                    get=cards.get, thoughts=SimpleNamespace(get=cards.get))
        engine = SimpleNamespace(thoughts=selection,
                                 _is_parallel_alternative=lambda _: False,
                                 _content=lambda a: {'text': a.text},
                                 _basis=lambda a: {'thought_id': a.id, 'version': a.version})
        research = QuestionResearch(engine, 'How many rulers are needed?')
        research.event_ids.add('same')
        research.seed_support_candidates('same', (parent.id, parent.version))
        self.assertEqual([x['thought_id'] for x in research.support_candidates], ['kit-contents'])
        self.assertEqual(research.bound_heads, {('kit-contents', 2)})
        offered = research.support_candidates[0]['support'][0]
        self.assertTrue(offered['question_ground_candidate'])
        _, bases = research.catalog().resolve([offered['fragments'][0]['option']])
        self.assertEqual((bases[0]['thought_id'], bases[0]['version']), ('kit-contents', 2))
        self.assertNotIn('event_id', bases[0])
        self.assertNotIn(parent.id, research.opened)


class IdentityCandidateTests(unittest.TestCase):
    def setUp(self):
        def card(key, grounds, version=1, verification="accepted"):
            return SimpleNamespace(id=key, version=version, text=key,
                       origin={'kind':'source_interpretation','event_id':'initial'},
                       bases=grounds, metadata={'verification':verification})
        self.parent = card("parent", ({"event_id":"trigger"},))
        self.refined = card("refined", ({"thought_id":"refined","version":1},{"event_id":"trigger"}),2)
        outside = card("other", ({"event_id":"outside"},))
        cards = {x.id:x for x in (self.parent, self.refined, outside)}
        get = lambda key, version=None: cards.get(key)
        self.engine = SimpleNamespace(thoughts=SimpleNamespace(list_thoughts=lambda: list(cards.values()),
                      permits_capture_event=lambda x:x=="trigger", get=get,
                      thoughts=SimpleNamespace(get=get)), _is_parallel_alternative=lambda _:False,
                      _fresh=lambda _:True, question_texts=lambda _:(),
                      _content=lambda x:{"text":x.text},
                      _basis=lambda x:{"thought_id":x.id,"version":x.version})
        self.r = QuestionResearch(self.engine, "What is Rivener?")
        self.r.initial_context = [{}]
        self.r.event_ids.add("trigger")

    def test_parent_with_no_question_is_comparison_candidate_not_other_support(self):
        self.r.seed_support_candidates("trigger", ("parent",1))
        self.r.seed_candidates("trigger", ("parent",1))
        self.assertEqual([x['thought_id'] for x in self.r.reuse_candidates], ["parent"])
        self.assertEqual(self.r.reuse_candidates[0]["questions"], ())
        self.assertNotIn("parent", self.r.support_candidate_ids)

    def test_current_refined_head_supported_by_admitted_new_utterance(self):
        self.r.seed_support_candidates("trigger", ("parent",1))
        self.assertEqual([x['thought_id'] for x in self.r.support_candidates], ["refined"])
        self.assertIn(("refined",2), self.r.bound_heads)

    def test_historical_parent_is_not_reused_as_active_card(self):
        self.r.seed_candidates("trigger", ("refined",1))
        self.assertEqual(self.r.reuse_candidates, [])

    def test_snapshot_parent_stays_evidence_only_after_live_head_advances(self):
        current = SimpleNamespace(**{**vars(self.parent), 'version': 2})
        self.engine.thoughts.thoughts.get = lambda key: current if key == 'parent' else None
        self.r.seed_candidates('trigger', ('parent', 1))
        self.assertEqual(self.r.reuse_candidates, [])
        self.r.thought_ids.add('parent')
        material = self.r.read({'action': 'thought', 'id': 'parent'})
        self.assertEqual(material['version'], 1)
        with self.assertRaisesRegex(ModelError, 'historical question origin'):
            self.r.existing_answer('parent')


    def test_reuse_candidates_follow_exact_thought_bases_to_same_dialogue(self):
        answer = SimpleNamespace(id='answer', version=1, text='Rivener operates a warehouse.',
            origin={'kind':'inference'}, bases=({'thought_id':'parent','version':1},),
            metadata={'verification':'accepted'})
        foreign = SimpleNamespace(id='foreign', version=1, text='Rivener is unrelated.',
            origin={'kind':'inference'}, bases=({'thought_id':'other','version':1},),
            metadata={'verification':'accepted'})
        selection = self.engine.thoughts
        old_get = selection.get
        cards = {'answer':answer,'foreign':foreign}
        def get(key, version=None):
            row = cards.get(key) or old_get(key)
            return row if row is not None and version in (None,row.version) else None
        selection.get = get
        selection.thoughts.get = get
        selection.list_thoughts = lambda: [self.parent, answer, foreign]
        selection.search_text = lambda *_, eligible_ids, **kw: [cards[k] for k in eligible_ids]
        self.engine.question_texts = lambda row: ('What is Rivener?',) if row.id in cards else ()
        self.r.seed_candidates('trigger', ('parent',1))
        self.assertEqual([r['thought_id'] for r in self.r.reuse_candidates], ['parent','answer'])
        self.assertEqual(self.r.raw_anchors(answer.bases), {'trigger'})
        self.assertEqual(self.r.raw_anchors(foreign.bases), set())
        self.assertEqual(self.r.raw_anchors([{'thought_id':'parent','version':9}]), set())



class FollowupDependencyCoverageTests(unittest.TestCase):
    def test_both_agents_distinguish_event_identity_from_timing(self):
        thought = 'Reserve A4 paper until the delivery.'
        calls = []

        class Agent:
            def turn(self, request, **_):
                calls.append(request['operation'])
                self_test.assertIn('ask separately when that specific event is expected',
                                   request['instruction'])
                self_test.assertEqual(request['thoughts'], [{'slot': 0, 'text': thought}])
                if request['operation'] == 'followup_draft':
                    return {'groups': [{'slot': 0, 'questions': [
                        {'question': 'What ends the reserve?', 'basis': 'until the delivery'},
                    ]}]}
                self_test.assertIn('add a missing question', request['instruction'])
                return {'edits': [{'slot': 0, 'index': None, 'action': 'add',
                                   'question': 'When is the A4 paper delivery expected?',
                                   'basis': 'until the delivery', 'reason': 'missing_meaning'}]}

        self_test = self
        with FrozenApplicationCycle(lambda: nullcontext(Agent()), lambda: nullcontext(Agent())) as cycle:
            group, = cycle.followup_questions([thought])
        self.assertEqual(calls, ['followup_draft', 'followup_verify'])
        self.assertEqual([x['question'] for x in group['questions']],
                         ['What ends the reserve?', 'When is the A4 paper delivery expected?'])


if __name__ == '__main__':
    unittest.main()
