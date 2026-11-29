"""Fixed-label diagnostic tests, fake Git only."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec,spec_from_loader
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

loader=SourceFileLoader('publish_cloud_dist_diagnostics',str(Path(__file__).resolve().parents[1]/'tools'/'publish-cloud-dist'))
module=module_from_spec(spec_from_loader(loader.name,loader))
loader.exec_module(module)

class MirrorDiagnostics(unittest.TestCase):
    def test_distinct_operations_omit_raw_command_context(self):
        for op, raw, expected in (
            ('dist_lookup','could not read Username for https://fixture-secret','authentication_failed'),
            ('dist_fetch','403 Authorization: fixture-secret','access_denied'),
            ('source_lookup','Could not resolve host fixture-secret','transport_failed'),
            ('dist_push','non-fast-forward fixture-secret','ref_conflict'),
            ('dist_push','other server text fixture-secret','remote_git_failed'),
        ):
            with patch.object(module,'git',side_effect=ValueError(raw)):
                with self.assertRaises(ValueError) as raised:
                    module.remote_git(op,Path('.'),'ignored',env={'TOKEN':'fixture-secret'})
                self.assertEqual(str(raised.exception),f'{op}: {expected}')
                self.assertTrue(raised.exception.__suppress_context__)
    def test_same_success_object_arguments_and_environment(self):
        result=SimpleNamespace(stdout='unchanged')
        env={'TOKEN':'fixture'}
        with patch.object(module,'git',return_value=result) as mock:
            self.assertIs(module.remote_git('dist_fetch',Path('x'),'fetch','origin',env=env),result)
        mock.assert_called_once_with(Path('x'),'fetch','origin',env=env)
