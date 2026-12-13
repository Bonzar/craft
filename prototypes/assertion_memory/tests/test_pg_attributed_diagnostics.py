import json
import unittest
from unittest.mock import MagicMock, patch

from ..model import ModelError
from ..pg_current_attributed_worker import run_attributed_group


class AttributedDiagnostics(unittest.TestCase):
    def test_provider_error_and_unsupported_draft_keep_terminal_and_explain_phase(self):
        names = ('fixture-user','fixture-assistant')
        events = [dict(id=name,session_id='fixture',turn_id=name,prompt='Synthetic input.',
                       actor=actor,source=f'capture://fixture/{role}',scope='fixture',
                       recorded_at='2035-04-02T00:00:00+00:00',metadata=json.dumps({'role':role}))
                  for name,(actor,role) in zip(names,(('source fixture','user'),('assistant:fixture','assistant')))]
        cases = ((ModelError('synthetic provider failure'),'provider_or_source_validation'),
                 ({name:[] for name in names},'draft_cardinality'))
        for outcome,phase in cases:
            with self.subTest(phase=phase):
                connection = MagicMock()
                connection.autocommit = True
                cursor = connection.cursor.return_value.__enter__.return_value
                cursor.fetchone.side_effect = [(events,'1'*32),(True,)]
                diagnostics = []
                with patch('prototypes.assertion_memory.pg_current_attributed_worker.FrozenSingleSource') as source:
                    method = source.return_value.extract_sources
                    if isinstance(outcome,Exception):
                        method.side_effect = outcome
                    else:
                        method.return_value = outcome
                    result = run_attributed_group(lambda:connection,'pg72_data_test','a'*64,None,
                                                  diagnostics=diagnostics)
                self.assertEqual(result,'batch_semantic_no_unsupported')
                self.assertEqual(diagnostics,[dict(phase=phase,result=result)])
                self.assertIn('block_current_attributed_group',cursor.execute.call_args.args[0])
