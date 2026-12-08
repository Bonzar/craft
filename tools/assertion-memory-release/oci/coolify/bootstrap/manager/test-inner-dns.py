import sys
from pathlib import Path
import unittest
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE / 'gitops'), str(HERE.parents[2] / 'portainer-gitops')]

from network_config import inner_dns


class InnerDnsTests(unittest.TestCase):
    def test_existing_config_remains_no_override(self):
        self.assertEqual(inner_dns({'admin_password': 'fixture only', 'test': {}}), ())

    def test_private_resolvers_remain_ordered_and_are_canonical(self):
        self.assertEqual(inner_dns({'inner_dns': ['10.1.0.2', 'fd12::0053']}),
                         ('10.1.0.2', 'fd12::53'))

    def test_reject_invalid_loopback_nonprivate_and_nonliteral(self):
        invalid = ([], None, '10.0.1.2', ['8.8.8.8'], ['127.0.0.11'], ['::1'],
                   ['169.254.0.2'], ['fd12::53%eth0'], ['10.0.0.2'] * 2,
                   ['--option'], ['10.0.0.2\narg'], [42], ['10.0.0.2'] * 4)
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                inner_dns({'inner_dns': value})


if __name__ == '__main__':
    unittest.main()
