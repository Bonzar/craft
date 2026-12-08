import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

S = importlib.util.spec_from_file_location('lane', Path(__file__).with_name('render-test-lane.py'))
lane = importlib.util.module_from_spec(S)
S.loader.exec_module(lane)


class RenderTests(unittest.TestCase):
    def test_local_and_remote_transport(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root).resolve()
            config = root / 'manager.json'
            target = root / 'runtime-test' / 'base'
            target.mkdir(parents=True)
            (target / 'codex').mkdir(mode=0o700)
            settings = target / 'settings.json'
            settings.write_text('{}')
            settings.chmod(0o600)
            tls = root / 'runtime-test' / 'ingress-tls'
            tls.mkdir()
            (tls/'chain.pem').write_text('chain')
            key = tls/'key.pem'
            key.write_text('key')
            key.chmod(0o600)
            for base, bind in (('http://my-base:8891', None), ('https://base.private.example:443', '10.1.2.3'), ('http://my-base:8891', '0.0.0.0')):
                with self.subTest(base=base):
                    config.write_text(json.dumps({'test':{'base':{},'visual':{}},
                        'admin_password':'not-delivered-private', 'test_lane':{
                            'base_browser_upstream':base,'visual_upstream':'http://my-visual:8829',
                            'https_hostname':'owner.private.test','nginx_image':'nginx@sha256:'+'a'*64,
                            **({'host_bind_ip':bind} if bind is not None else {})}}))
                    config.chmod(0o600)
                    actual_stat = Path.stat
                    def stat_as_service(path, *args, **kwargs):
                        from types import SimpleNamespace
                        s = actual_stat(path, *args, **kwargs)
                        if path in (target/'codex', settings):
                            return SimpleNamespace(st_mode=s.st_mode, st_nlink=s.st_nlink, st_uid=10000)
                        if path == key:
                            return SimpleNamespace(st_mode=s.st_mode, st_nlink=s.st_nlink, st_uid=101)
                        return s
                    with patch.object(Path,'stat',stat_as_service):
                        if bind == '0.0.0.0':
                            with self.assertRaises(ValueError):
                                lane.render(config)
                            continue
                        overlay, include = lane.render(config)
                    mount_info = overlay['services']['manager']
                    self.assertEqual(set(mount_info), {'volumes'} if bind is None else {'volumes','ports'})
                    if bind:
                        self.assertEqual(mount_info['ports'], [dict(target=8443,published='443',host_ip=bind,protocol='tcp')])
                    self.assertEqual([item['target'] for item in mount_info['volumes']],
                                     ['/run/craft-runtime/test/base/settings.json','/run/craft-runtime/test/base/codex','/run/craft-runtime/test/ingress-tls'])
                    self.assertTrue(all(item['read_only'] and not item['bind']['create_host_path']
                                        for item in mount_info['volumes']))
                    self.assertNotIn('not-delivered-private', json.dumps(overlay) + include)
                    self.assertIn(f'set $upstream {base};', include)
                    self.assertIn('location ^~ /api/v1/', include)
                    self.assertIn('proxy_set_header Host $http_host;', include)
                    self.assertIn('proxy_buffering off;', include)
                    self.assertIn('location / { return 404; }', include)
                    self.assertIn('listen 8443 ssl;', include)
                    self.assertEqual('proxy_ssl_verify on;' in include, base.startswith('https:'))
                    self.assertEqual('proxy_ssl_name base.private.example;' in include, base.startswith('https:'))
                    rendered = root / 'rendered'
                    rendered.write_text(include)
                    lane.publish_ingress(config, rendered)
                    self.assertEqual((tls/'nginx.conf').read_text(), include)

    def test_actual_lifecycle_cold_repeat_and_disable(self):
        code = Path(__file__).with_name('manager.sh').read_text()
        lifecycle = code.split('# Engine-owned TEST browser network.', 1)[1].split('wait "$daemon"',1)[0].split('\n',1)[1]
        harness = r'''set -eu
config=example-json
case_name=$1
state=$2
jq() {
    case "$2" in
        'has("test_lane")') test "$case_name" != off ;;
        *nginx_image*) printf 'nginx@sha256:%064d\n' 0 ;;
        *host_bind_ip*) if [ "$case_name" = bind ]; then echo '10.1.2.3'; fi ;;
        *) exit 90 ;;
    esac
}
ingress_identity() { echo verified-input; }
docker() {
    case "$1 $2" in
        'network inspect')
            test -f "$state/network" || return 1
            if [ "$#" -gt 3 ]; then echo 'bridge 1'; fi ;;
        'network create') touch "$state/network"; echo network ;;
        'container inspect') test -f "$state/container" ;;
        'inspect -f')
            case "$3" in
                *test-browser-input*) echo verified-input ;;
                *test-browser*) echo 1 ;;
                *Running*) echo true ;;
                *) exit 91 ;;
            esac ;;
        'run -d')
            touch "$state/container"
            printf '%s\n' "$@" >> "$state/runs" ;;
        'exec craft-owner-ingress-test')
            test "$3 $4 $5" = 'nginx -t -q' ;;
        'rm -f')
            rm -f "$state/container" ;;
        *) exit 92 ;;
    esac
}
'''
        with tempfile.TemporaryDirectory() as root:
            def run(mode):
                subprocess.run(['sh','-s',mode,root], input=harness+lifecycle,
                               text=True, check=True, capture_output=True)
            state = Path(root)
            run('off')
            self.assertFalse((state/'network').exists())
            run('local')
            first = (state/'runs').read_text()
            self.assertNotIn('--publish', first)
            self.assertNotIn('docker.sock', first)
            self.assertIn('craft-test-browser', first)
            self.assertIn('--cap-drop\nALL', first)
            run('local')
            self.assertEqual((state/'runs').read_text(), first)
            run('off')
            self.assertFalse((state/'container').exists())
            run('bind')
            self.assertIn('--publish\n8443:8443', (state/'runs').read_text()[len(first):])

    def test_denies_dangerous_endpoints(self):
        for value in ['http://127.0.0.1:8891','http://8.8.8.8:8891',
                      'http://my-base:8891/api','http://node.example:8891','https://1.1.1.1:443',
                      'https://base.private.example:443#secret','http://my-base:8891;include',
                      'https://base.private.example','http://0x7f000001:8891']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                lane.upstream(value, allow_verified_https=True)
        with self.assertRaises(ValueError):
            lane.upstream('https://base.private.example:443', allow_verified_https=False)

    def test_denies_symlink_and_world_readable_input(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root).resolve()
            original = root / 'original'
            original.write_text('secret')
            pointer = root / 'pointer'
            pointer.symlink_to(original)
            for path in (original, pointer):
                with self.assertRaises(ValueError):
                    lane.exact_path(path, directory=False, protected=True)


if __name__ == '__main__':
    unittest.main()
