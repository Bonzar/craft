import subprocess
import sys
from pathlib import Path
import unittest
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE / 'gitops'), str(HERE.parents[2] / 'portainer-gitops')]

from network_config import docker_hub_mirror, inner_dns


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


class DockerHubMirrorTests(unittest.TestCase):
    def test_closed_optional_config(self):
        allowed = 'https://mirror.gcr.io'
        self.assertEqual(docker_hub_mirror({}), '')
        self.assertEqual(docker_hub_mirror({'docker_hub_mirror': allowed}), allowed)
        for value in (None, False, '', 1, [], {}, 'http://mirror.gcr.io',
                      'https://mirror.gcr.io/', 'https://mirror.gcr.io:443',
                      'https://mirror.gcr.io?foo=bar', 'https://evil@mirror.gcr.io',
                      'https://mirror.gcr.io.evil.invalid', 'https://mirror.gcr.io\n--debug'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                docker_hub_mirror({'docker_hub_mirror': value})

    def test_actual_shell_helper_only_appends_to_daemon_argv(self):
        body = (HERE / 'manager.sh').read_text().split('start_nested_engine() {', 1)[1]
        shell = 'start_nested_engine() {' + body.split('start_nested_engine "$@" &', 1)[0]
        # Replace exec only at the process boundary; nothing else calls Docker.
        shell = shell.replace('exec dockerd ', 'dockerd ')
        boot = """
        DOCKER_HOST=unix:///test/nested.sock
        docker_hub_mirror=$1
        shift
        dockerd() { printf '%s\n' "$@"; }
        start_nested_engine "$@"
        printf 'portainer:%s\n' "$*"
        """
        for value in ('', 'https://mirror.gcr.io'):
            with self.subTest(mirror=value):
                result = subprocess.run(['sh', '-s', value, '--dns', '10.0.0.2'],
                                        input=shell + boot, text=True, check=True,
                                        capture_output=True)
                want = ['--host=unix:///test/nested.sock',
                        '--pidfile=/run/craft-engine/docker.pid', '--storage-driver=overlay2',
                        '--dns', '10.0.0.2']
                if value:
                    want.append('--registry-mirror=' + value)
                want.append('portainer:--dns 10.0.0.2')
                self.assertEqual(result.stdout.splitlines(), want)


if __name__ == '__main__':
    unittest.main()
