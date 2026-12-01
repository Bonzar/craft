import unittest
from types import SimpleNamespace

from prototypes.assertion_memory.capture_question_research import QuestionResearch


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


if __name__ == '__main__':
    unittest.main()
