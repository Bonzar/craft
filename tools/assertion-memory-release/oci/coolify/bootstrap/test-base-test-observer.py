from dataclasses import replace
from importlib.machinery import SourceFileLoader
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main

d = SourceFileLoader('observer', str(Path(__file__).with_name('base-test-observer.py'))).load_module()
ID = 'sha256:' + '1' * 64
OLD = 'ghcr.io/bonzar/assertion-memory@sha256:' + '2' * 64
NEW = 'ghcr.io/bonzar/assertion-memory@sha256:' + '3' * 64
BIND = d.Binding('fixture-service', 'fixture-env', 'fixed-container')
CONTROL = d.ControlProof(BIND.service_uuid, BIND.env_uuid, NEW, True, True, ('base',), 'running', 'visual-stable')
HEALTH = d.HealthProof(200, 401, 200, False)


class ObserverTests(TestCase):
    def setUp(self):
        self.commands = []
        self.rows = [[NEW]]
        self.digest_refs = [OLD]
        self.health = HEALTH
        self.control = CONTROL
        self.changed = False
        self.present = True

    def fake_run(self, args, **kwargs):
        self.commands.append(args)
        if args[3:5] == ['container', 'ls']:
            rows = ['fixed-container'] if self.present else []
        elif args[3] == 'container':
            rows = ['a' * 64, ID, True, 'new' if self.changed else 'started']
        else:
            rows = [ID, self.digest_refs, '4' * 40, 'assertion-memory-v1.2.3']
        return SimpleNamespace(stdout='\n'.join(map(json.dumps, rows)))

    def observe(self, **kw):
        options = dict(requested_uuid=BIND.service_uuid, challenge='5' * 48,
                       docker=d.LocalDockerInspect(run=self.fake_run),
                       control=lambda: self.control, health=lambda: self.health)
        return d.observe(BIND, **(options | kw))

    def test_running_digest_is_not_echoed_from_configured_digest(self):
        observed = self.observe()
        self.assertEqual(observed['runtime']['base']['image'], OLD)
        self.assertEqual(observed['configured']['base'], NEW)
        self.assertEqual(observed['checks']['base_authenticated'], 200)
        inspect = [cmd for cmd in self.commands if cmd[4] == 'inspect']
        self.assertEqual([cmd[3] for cmd in inspect], ['container', 'image', 'container'])
        self.assertEqual([cmd[-1] for cmd in inspect], ['fixed-container', ID, 'fixed-container'])

    def test_wrong_target_or_control_fails_before_docker(self):
        with self.assertRaises(d.Unavailable):
            self.observe(requested_uuid='foreign')
        self.control = replace(CONTROL, key_bound_mutations=False)
        with self.assertRaises(d.Unavailable):
            self.observe()
        self.assertEqual(self.commands, [])

    def test_ambiguous_or_unhealthy_running_image_is_not_confirmed(self):
        self.digest_refs = [OLD, NEW]
        with self.assertRaisesRegex(d.Unavailable, 'ambiguous'):
            self.observe()
        self.digest_refs = [OLD]
        self.health = replace(HEALTH, base_unauthenticated=200)
        with self.assertRaisesRegex(d.Unavailable, 'health'):
            self.observe()

    def test_admitted_stopped_and_transient_have_no_runtime(self):
        self.present = False
        self.control = replace(CONTROL, state='stopped')
        stopped = self.observe()
        self.assertEqual((stopped['observation'], stopped['runtime']['base']), ('stopped', None))
        self.control = replace(CONTROL, state='replacing')
        pending = self.observe()
        self.assertEqual((pending['observation'], pending['runtime']['base']), ('transient', None))
        self.control = replace(CONTROL, members=('base', 'visual'))
        with self.assertRaises(d.Unavailable):
            self.observe()

    def test_confirmed_replacement_discards_raced_running_sample(self):
        self.control = replace(CONTROL, state='replacing')
        def changed_health():
            self.changed = True
            return HEALTH
        witnessed = self.observe(health=changed_health)
        self.assertEqual((witnessed['observation'], witnessed['runtime']['base']), ('transient', None))

    def test_container_replacement_during_health_blocks_receipt(self):
        def changed_health():
            self.changed = True
            return HEALTH
        with self.assertRaisesRegex(d.Unavailable, 'changed during'):
            self.observe(health=changed_health)


if __name__ == '__main__':
    main()
