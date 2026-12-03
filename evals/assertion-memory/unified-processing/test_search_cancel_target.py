"""Model-free coverage of the exact successor shortlist, not its verdict."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

path = Path(__file__).resolve().parents[3] / 'prototypes/assertion_memory/capture_question_research.py'
tree = ast.parse(path.read_text())
owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'QuestionResearch')
method = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == 'seed_candidates')
env = {}
exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), env)
seed = env['seed_candidates']


def row(key, source='plan-event', version=1, kind='source_interpretation', accepted=True):
    return SimpleNamespace(id=key, version=version, origin={'kind':kind},
                           metadata={'verification':'accepted' if accepted else 'rejected'},
                           bases=[{'event_id':source}])


def research(rows, heads, *, assertion=True):
    index = {r.id:r for r in rows}
    r = SimpleNamespace(initial_context=[1], event_ids={'plan-event','cancel-event'},
                        assertion=object() if assertion else None, question='Отмена',
                        opened={}, thought_ids=set(), records=[], bases=[],
                        reuse_candidates=[], successor_candidates=[],
                        raw_anchors=lambda vals: {v['event_id'] for v in vals},
                        existing_answer=index.__getitem__,
                        read=lambda q: {'thought_id':q['id'], 'version':index[q['id']].version},
                        engine=SimpleNamespace(question_texts=lambda v: ['Сведения?'] if v.origin['kind']=='inference' else [],
                                               _is_parallel_alternative=lambda _:False))
    r.selection = SimpleNamespace(thoughts=SimpleNamespace(get=heads.get), get=index.get,
                                  list_thoughts=lambda:rows,
                                  search_text=lambda q,limit,eligible_ids:
                                      [v for v in rows if v.id in eligible_ids][:limit])
    return r


class SourceUpdateTarget(unittest.TestCase):
    def test_source_fact_without_question_is_exact_candidate(self):
        plan = row('active-plan')
        answer = row('derived-answer', kind='inference')
        r = research([answer,plan], {'active-plan':plan,'derived-answer':answer})
        seed(r, 'cancel-event')
        self.assertEqual(r.successor_candidates[0],
                         {'thought_id':'active-plan','version':1,'questions':[],'direct_source_target':True})
        self.assertIn('derived-answer',[v['thought_id'] for v in r.successor_candidates])

    def test_only_current_accepted_prior_admitted_source_fact(self):
        rows = [row('archived'),row('other-conversation','other-source'),
                row('same-source','cancel-event'),row('rejected',accepted=False)]
        heads = {v.id:v for v in rows}
        heads['archived'] = row('archived',version=2)
        r = research(rows,heads)
        seed(r,'cancel-event')
        self.assertEqual(r.successor_candidates,[])

    def test_plain_questions_do_not_get_extra_successor_lane(self):
        plan = row('active-plan')
        r = research([plan],{'active-plan':plan},assertion=False)
        seed(r,'cancel-event')
        self.assertEqual(r.successor_candidates,[])


if __name__ == '__main__':
    unittest.main()
