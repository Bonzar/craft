from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import TestCase, main
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).parent
observer = SourceFileLoader('observer', str(ROOT/'base-test-observer.py')).load_module()
deploy = SourceFileLoader('deploy', str(ROOT.parent.parent/'deploy-base-test.py')).load_module()
SERVICE, ENV = 'synthetic-service-001', 'synthetic-environment-001'
REGISTRY = 'ghcr.io/bonzar/assertion-memory@sha256:'
OLD, NEW = REGISTRY + '1' * 64, REGISTRY + '2' * 64
SOURCE, TAG = 'a' * 40, 'assertion-memory-v1.2.3'
BIND = observer.Binding(SERVICE, ENV, 'fixed-test-container')


class Contract(TestCase):
    def test_write_and_runtime_receipt_use_independent_inputs(self):
        class Fixture:
            configured, live = OLD, OLD
            events = []

            def container(self, name):
                self.events.append(('inspect', name, self.live))
                return observer.Container(
                    ('a' if self.live == OLD else 'b') * 64, 'sha256:' + '3' * 64, True, 'timestamp')

            def image(self, _exact_id):
                return {'image': self.live, 'source_sha': SOURCE, 'release_tag': TAG}

            def read_control(self):
                return observer.ControlProof(SERVICE, ENV, self.configured, True, True, ('base',), 'running', 'visual-stable')

            def endpoint(self, url):
                parts = urlsplit(url)
                self.assert_route(parts.path)
                args = parse_qs(parts.query)
                return observer.observe(BIND, requested_uuid=args['service_uuid'][0],
                    challenge=args['challenge'][0], docker=self, control=self.read_control,
                    health=lambda: observer.HealthProof(200, 401, 200, False))

            @staticmethod
            def assert_route(path):
                assert path == '/v1/craft-test/observe'

            def api(self, verb, _route, body=None):
                self.events.append((verb, self.configured, self.live))
                if verb == 'GET':
                    return {'uuid': SERVICE, 'status': 'running'}
                if verb == 'PATCH':
                    self.configured = body['value']
                if verb == 'POST':
                    self.live = self.configured

        f = Fixture()
        result = deploy.deploy(f.api, f.endpoint, service=SERVICE, env_uuid=ENV,
                               image=NEW, source=SOURCE, tag=TAG)
        self.assertRegex(result, r'^[0-9a-f]{64}$')
        self.assertIn(('POST', NEW, OLD), f.events)
        self.assertIn(('inspect', BIND.container_name, NEW), f.events)


if __name__ == '__main__':
    main()
