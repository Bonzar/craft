import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

p = Path(__file__).resolve().parents[3] / 'prototypes/assertion_memory/processing_duplicates.py'
tree = ast.parse(p.read_text())
method = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'shared_primary_sources')
scope = {}
exec(compile(ast.Module(body=[method],type_ignores=[]),str(p),'exec'),scope)
shared = scope['shared_primary_sources']


def card(key, version, *bases):
    return SimpleNamespace(id=key, version=version, bases=bases)


class PairProvenanceTest(unittest.TestCase):
    def test_shared_occurrence_is_found_via_exact_historical_link(self):
        left = card('left',1,{'event_id':'same-plan'},{'event_id':'first-report'})
        right = card('right',2,{'thought_id':'plan','version':1},{'event_id':'repeated-report'})
        plan = card('plan',1,{'event_id':'same-plan'})
        archive = SimpleNamespace(get=lambda *keys: plan if keys==('plan',1) else None)
        self.assertEqual(shared(archive,[left,right]),['same-plan'])

    def test_alias_or_new_head_is_not_used_for_old_pin(self):
        left = card('left',1,{'event_id':'original-event'})
        right = card('right',2,{'thought_id':'plan','version':1})
        for wrong in (card('alias',1,{'event_id':'original-event'}),card('plan',2,{'event_id':'original-event'})):
            self.assertEqual(shared(SimpleNamespace(get=lambda *args:wrong),[left,right]),[])

    def test_incomplete_budget_does_not_emit_partial_evidence(self):
        left = card('left',1,{'thought_id':'unread','version':1},{'event_id':'shared'})
        right = card('right',2,{'event_id':'shared'})
        self.assertEqual(shared(SimpleNamespace(get=lambda *args:None),[left,right],budget=1),[])
