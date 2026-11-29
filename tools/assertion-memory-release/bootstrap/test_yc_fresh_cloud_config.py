import json
import unittest

from yc_fresh_cloud_config import BUNDLE, SITE, STAGED_SITE, cloud_config, fresh_context


class FreshSeedTest(unittest.TestCase):
    def test_seed_exposes_public_routes_only_and_hands_first_start_to_pair_receiver(self):
        spec = dict(service_user='memory', pair_root='/srv/memory/pair',
                    controller_root='/opt/trusted', python='/usr/bin/python3',
                    runtime_environment='/etc/memory/managed.env',
                    base_state_dir='/var/lib/memory', base_browser_port=8100,
                    base_private_port=8101, visual_port=8102)
        pins = {f'/opt/trusted/tools/assertion-memory-release/bootstrap/{m}.py':'a'*64
                for m in ('supervisor_pair','receiver_pair_port','provision_consumer','new_host')}
        cloud = cloud_config(spec, hostname='memory.example.test',
                             cert_file='/etc/ssl/example.crt', key_file='/etc/ssl/example.key',
                             controller_pins=pins)
        data = json.loads(cloud.split('\n',1)[1])
        written = {f['path']:f['content'] for f in data['write_files']}
        self.assertNotIn(SITE,written)
        self.assertIn(f'include {BUNDLE}/assertion-memory-pair-locations.conf;',written[STAGED_SITE])
        routes = written[BUNDLE+'/assertion-memory-pair-locations.conf']
        self.assertIn('127.0.0.1:8100',routes)
        self.assertIn('127.0.0.1:8102',routes)
        self.assertNotIn('8101',routes)
        self.assertIn('proxy_buffering off;',routes)
        boot = data['runcmd'][0][2]
        self.assertLess(boot.index('sha256sum'),boot.index('/usr/bin/install'))
        self.assertIn('systemctl enable assertion-memory-pair.service',boot)
        self.assertNotIn('--now',boot)
        self.assertEqual((fresh_context(spec).bundle,fresh_context(spec).config_owner_uid),(BUNDLE,0))
        with self.assertRaises(ValueError):
            cloud_config(spec, hostname='injected;name.test',cert_file='/etc/a.crt',
                         key_file='/etc/b.key',controller_pins=pins)
