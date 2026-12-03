import ast
from pathlib import Path
from types import SimpleNamespace as NS
import unittest

module = ast.parse((Path(__file__).resolve().parents[3] / 'prototypes' / 'assertion_memory' / 'capture_question_research.py').read_text())
cls = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == 'QuestionResearch')
fn = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == 'seed_unbound_raw')
env = {'ModelError': ValueError}
exec(compile(ast.Module(body=[fn], type_ignores=[]), __file__, 'exec'), env)
seed = env['seed_unbound_raw']


class RawSeedTest(unittest.TestCase):
    def subject(self, data=(), existing=(), cutoff=()):
        offered, searches = [], []
        data = dict(data)

        def search(arg):
            searches.append(arg)
            return {'sources': list(data)}

        def raw_packet(key, *, context_limit):
            self.assertEqual(context_limit, 0)
            return data[key]

        def offer(pairs):
            offered.extend(pairs)
            return [(pair[1]['event_id']) for pair in pairs]

        return NS(question='q'*1200, bases=list(existing), initial_context=list(cutoff),
                  selection=NS(capture_event_ids=lambda: tuple(data)),
                  search=search, engine=NS(_raw_packet=raw_packet), offer=offer), offered, searches

    @staticmethod
    def packet(key, role, text):
        return [({'text':text, 'origin':{'role':role}}, {'event_id':key})]

    def test_original_ids_roles_duplicates_and_budget(self):
        s, offered, searches = self.subject([
            ('used', self.packet('used','assistant','already used')),
            ('hidden', []),
            ('tool', self.packet('tool','tool','internal')),
            ('too-long', self.packet('too-long','user','x'*2501)),
            ('a', self.packet('a','assistant','statement without new thought')),
            ('a-copy', self.packet('a-copy','assistant','statement without new thought')),
            ('u', self.packet('u','user','question context')),
            ('c', self.packet('c','user','additional fact')),
            ('d', self.packet('d','assistant','another statement')),
        ], existing=[{'event_id':'used'}])
        seed(s)
        self.assertEqual(s.initial_context, ['a','u','c'])
        self.assertEqual(len(searches[0]),1000)
        self.assertTrue(all(r['dialogue_context'] == 'retrieved_original' for r,_ in offered))

    def test_bounded_scan_and_no_context_override(self):
        for existing, population in [(['bound-context'], 1), ([], 2049)]:
            s, offered, searches = self.subject(cutoff=existing)
            s.selection.capture_event_ids = lambda: range(population)
            seed(s)
            self.assertEqual((offered,searches), ([],[]))
            self.assertEqual(s.initial_context, existing)

    def test_conflicting_basis_id_rejected(self):
        s, _, _ = self.subject([('a', self.packet('unadmitted','assistant','not allowed'))])
        with self.assertRaisesRegex(ValueError, 'does not bind'):
            seed(s)
