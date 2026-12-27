import subprocess
import unittest
from unittest.mock import patch

import preflight


class SandboxProbe(unittest.TestCase):
    @patch('preflight.subprocess.run')
    def test_requires_success_and_exact_receipt(self, run):
        for status, output, expected in [
            (0, b'sandbox-check\n', True),
            (0, b'', False),
            (1, b'sandbox-check\n', False),
            (1, b'', False),
        ]:
            run.return_value = subprocess.CompletedProcess([], status, output)
            self.assertEqual(preflight.sandbox_ready(), expected)
            self.assertEqual(run.call_args.args[0], [
                '/usr/local/bin/codex', 'sandbox', 'linux', '--', '/bin/echo', 'sandbox-check'])
            self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)
