from copy import deepcopy
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import TestCase, main
from urllib.parse import parse_qs, urlsplit

d = SourceFileLoader('deploy_base_test', str(Path(__file__).with_name('deploy-base-test.py'))).load_module()
SERVICE, ENV = 'synthetic-service-001', 'synthetic-environment-001'
IMAGE = 'ghcr.io/bonzar/assertion-memory@sha256:' + '1' * 64
OLD = 'ghcr.io/bonzar/assertion-memory@sha256:' + '2' * 64
SRC, TAG = 'a' * 40, 'assertion-memory-v1.2.3'


class Fixture:
    def __init__(self):
        self.events = []
        self.clock = 0
        self.row = {'service_uuid': SERVICE, 'lane': 'test', 'product': 'base',
                    'env_uuid': ENV, 'capabilities': {'base_only_service': True,
                    'control_env_readback': True, 'docker_observation': True, 'key_bound_mutations': True},
                    'configured': {'base': OLD}, 'generation': 'old', 'observation': 'healthy',
                    'visual_generation': 'separate-visual-old',
                    'runtime': {'base': {'image': OLD, 'source_sha': 'b' * 40,
                                         'release_tag': 'assertion-memory-v1.2.2'}},
                    'checks': {'base_health': 200, 'base_unauthenticated': 401,
                               'base_authenticated': 200, 'mcp_publication': False}}
        self.api_uuid = SERVICE
        self.fail_post = False
        self.bad_readback = False
        self.never_observe = False
        self.healthy = True
        self.api_state = 'running'
        self.async_start = False
        self.posted = False
        self.warm_samples = 0
        self.change_visual_after_post = False

    def observer(self, path):
        target = urlsplit(path)
        assert target.path == '/v1/craft-test/observe'
        self.events.append(('observe',))
        if self.never_observe:
            raise TimeoutError('no observer')
        if self.posted and self.async_start:
            self.warm_samples += 1
            if self.warm_samples == 1:
                return dict(deepcopy(self.row), observation='transient', challenge=parse_qs(target.query)['challenge'][0])
            self.api_state = 'running'
            self.row.update(generation='new', observation='healthy',
                            runtime={'base': dict(image=IMAGE, source_sha=SRC, release_tag=TAG)},
                            checks={'base_health': 200, 'base_unauthenticated': 401,
                                    'base_authenticated': 200, 'mcp_publication': False})
        return dict(deepcopy(self.row), challenge=parse_qs(target.query)['challenge'][0])

    def api(self, verb, path, body=None):
        self.events.append((verb, path, body))
        if verb == 'GET':
            return {'uuid': self.api_uuid, 'status': self.api_state}
        if verb == 'PATCH' and not self.bad_readback:
            self.row['configured']['base'] = body['value']
        if verb == 'POST':
            self.posted = True
            if self.change_visual_after_post:
                self.row['visual_generation'] = 'visual-mutated'
            if self.async_start:
                self.api_state = 'queued'
                return
            if self.fail_post:
                raise TimeoutError('unknown result')
            if self.healthy:
                self.row['generation'] = 'new'
                self.row['runtime']['base'] = dict(image=IMAGE, source_sha=SRC, release_tag=TAG)

    def advance(self, n):
        self.clock += n

    def run(self, **kw):
        params = dict(service=SERVICE, env_uuid=ENV, image=IMAGE, source=SRC, tag=TAG)
        return d.deploy(self.api, self.observer, **(params | kw),
                        now=lambda: self.clock, delay=self.advance)


class DeployTest(TestCase):
    def writes(self, fixture):
        return [event for event in fixture.events if event[0] in ('PATCH','POST')]

    def test_exact_target_single_patch_restart_and_independent_readback(self):
        f = Fixture()
        self.assertEqual(f.run(), 'new')
        endpoint = '/api/v1/services/' + SERVICE
        self.assertEqual(self.writes(f), [
            ('PATCH', endpoint + '/envs', {'key':'BASE_IMAGE','value':IMAGE}),
            ('POST', endpoint + '/restart?latest=true', None)])
        self.assertEqual(f.events[0], ('observe',))
        self.assertEqual(f.events[3], ('observe',))

    def test_invalid_images_target_or_missing_observer_no_mutation(self):
        for fault in ('image', 'api-target', 'observer', 'wrong-lane', 'combined-service', 'unbounded-key', 'env'):
            with self.subTest(fault=fault):
                f = Fixture()
                kw = {}
                error = d.Refused
                if fault == 'image': kw['image'] = IMAGE.split('@')[0] + ':latest'
                if fault == 'api-target': f.api_uuid = 'other-test-target'
                if fault == 'observer': f.never_observe, error = True, TimeoutError
                if fault == 'wrong-lane': f.row['lane'] = 'prod'
                if fault == 'combined-service': f.row['capabilities']['base_only_service'] = False
                if fault == 'unbounded-key': f.row['capabilities']['key_bound_mutations'] = False
                if fault == 'env': f.row['env_uuid'] = 'different-env-record'
                with self.assertRaises(error):
                    f.run(**kw)
                self.assertEqual(self.writes(f), [])

    def test_bad_readback_and_unknown_post_are_not_retried(self):
        f = Fixture()
        f.bad_readback = True
        with self.assertRaisesRegex(d.Refused, 'readback'):
            f.run()
        self.assertEqual([x[0] for x in self.writes(f)], ['PATCH'])
        f = Fixture()
        f.fail_post = True
        with self.assertRaises(TimeoutError):
            f.run()
        self.assertEqual([x[0] for x in self.writes(f)], ['PATCH','POST'])

    def test_missing_runtime_health_never_reports_success(self):
        f = Fixture()
        f.healthy = False
        with self.assertRaisesRegex(d.Refused, 'deadline'):
            f.run()
        self.assertEqual([x[0] for x in self.writes(f)], ['PATCH','POST'])

    def test_unreconciled_prior_mutation_cannot_cause_a_restart(self):
        f = Fixture()
        f.row['configured']['base'] = IMAGE
        with self.assertRaisesRegex(d.Refused, 'unresolved'):
            f.run()
        self.assertEqual(self.writes(f), [])

    def test_stopped_start_queues_then_warms_up_then_reports_new_health(self):
        f = Fixture()
        f.api_state = 'stopped'
        f.async_start = True
        f.row.update(observation='stopped', generation=None, runtime={'base':None}, checks=None)
        self.assertEqual(f.run(), 'new')
        self.assertEqual(f.warm_samples, 2)
        self.assertEqual([x[:2] for x in self.writes(f)], [
            ('PATCH', '/api/v1/services/' + SERVICE + '/envs'),
            ('POST', '/api/v1/services/' + SERVICE + '/start')])

    def test_visual_change_cannot_be_accepted_or_restarted(self):
        f = Fixture()
        f.change_visual_after_post = True
        with self.assertRaisesRegex(d.Refused, 'Visual changed'):
            f.run()
        self.assertEqual([x[0] for x in self.writes(f)], ['PATCH','POST'])

    def test_same_exact_live_image_does_not_restart(self):
        f = Fixture()
        f.row['configured']['base'] = IMAGE
        f.row['runtime']['base'] = dict(image=IMAGE, source_sha=SRC, release_tag=TAG)
        self.assertEqual(f.run(), 'old')
        self.assertEqual(self.writes(f), [])


if __name__ == '__main__':
    main()
