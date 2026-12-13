import importlib.util
import json
import os
import shutil
import stat
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

S = importlib.util.spec_from_file_location('lane', Path(__file__).with_name('render-test-lane.py'))
lane = importlib.util.module_from_spec(S)
S.loader.exec_module(lane)


class RenderTests(unittest.TestCase):
    def test_postgres_evidence_requires_both_protected_bundles(self):
        with tempfile.TemporaryDirectory() as root:
            inputs = Path(root).resolve()
            self.assertEqual(lane.pg_test_evidence_mounts(inputs), [])
            proof = inputs / 'release-proof'
            trust = inputs / 'release-trust'
            proof.mkdir(mode=0o755)
            proof.chmod(0o755)
            with self.assertRaises((OSError, ValueError)):
                lane.pg_test_evidence_mounts(inputs)
            trust.mkdir(mode=0o755)
            trust.chmod(0o755)
            for filename in ('craft-oci-receipt.json', 'oci-manifest.json',
                             'receipt.bundle.jsonl', 'image.bundle.jsonl'):
                (proof / filename).touch(mode=0o644)
                (proof / filename).chmod(0o644)
            (trust / 'gh').touch(mode=0o755)
            (trust / 'trusted-root.jsonl').touch(mode=0o644)
            (trust / 'gh').chmod(0o755)
            (trust / 'trusted-root.jsonl').chmod(0o644)
            real_stat = Path.stat

            def protected_owner(path, *args, **kwargs):
                meta = real_stat(path, *args, **kwargs)
                if proof in (path, path.parent) or trust in (path, path.parent):
                    values = list(meta)
                    values[4] = 0
                    return os.stat_result(values)
                return meta

            with patch.object(Path, 'stat', protected_owner):
                actual = lane.pg_test_evidence_mounts(inputs)
                self.assertEqual(actual, [
                    {'type': 'bind', 'source': str(path),
                     'target': '/run/craft-runtime/test/base/' + path.name,
                     'read_only': True, 'bind': {'create_host_path': False}}
                    for path in (proof, trust)
                ])
                (trust / 'gh').chmod(0o775)
                with self.assertRaisesRegex(ValueError, 'file must be protected'):
                    lane.pg_test_evidence_mounts(inputs)
                (trust / 'gh').unlink()
                (trust / 'gh').symlink_to(trust / 'trusted-root.jsonl')
                with self.assertRaisesRegex(ValueError, 'file must be protected'):
                    lane.pg_test_evidence_mounts(inputs)

    @unittest.skipUnless(shutil.which("jq"), "Manager runtime requires jq")
    def test_manager_startup_parses_the_same_explicit_sites_shape(self):
        shell = Path(__file__).with_name("manager.sh").read_text()
        prefix = "jq -e '. as $config"
        policy = ". as $config" + shell.split(prefix, 1)[1].split("' \"$config\"", 1)[0]
        doc = dict(admin_password="a"*20, server_ca="x", server_chain="y", server_key="z")
        for stage in ("test", "prod"):
            doc[stage] = {"base": {}, "visual": {}}
            doc[stage+"_lane"] = dict(base_browser_upstream=f"http://base-{stage}:8891",
                visual_upstream=f"http://visual-{stage}:8829", https_hostname=f"{stage}.fixture.invalid",
                nginx_image="nginx@sha256:"+"a"*64)
        binding = dict(upstream="http://base-prod:8891", auth_ref=lane.SITES_AUTH_REF)
        doc["ingress_schema"] = 2
        doc["test_lane"]["sites_binding"] = None
        doc["prod_lane"]["sites_binding"] = binding

        def result():
            return subprocess.run(["jq", "-e", policy], input=json.dumps(doc),
                text=True, capture_output=True, env={**os.environ, "CRAFT_MANAGER_PROD_OPT_IN":"1"})
        self.assertEqual(result().returncode, 0)
        doc["test_lane"]["hosted_sites_ingress"] = False
        self.assertEqual(result().returncode, 1)
        del doc["test_lane"]["hosted_sites_ingress"]
        self.assertEqual(result().returncode, 0)
        del doc["ingress_schema"]
        self.assertEqual(result().returncode, 1)
        previous = doc["prod_lane"].pop("sites_binding")
        del doc["test_lane"]["sites_binding"]
        doc["test_lane"]["hosted_sites_ingress"] = False
        self.assertEqual(result().returncode, 0)
        del doc["test_lane"]["hosted_sites_ingress"]
        doc["test_lane"]["sites_binding"] = None
        doc["prod_lane"]["sites_binding"] = previous
        doc["ingress_schema"] = 2
        for invalid in (False, {**binding, "upstream":"http://base-test:8891"},
                        {**binding, "auth_ref":"elsewhere"}):
            doc["prod_lane"]["sites_binding"] = invalid
            self.assertEqual(result().returncode, 1)

    def test_normalized_sites_binding_has_only_existing_destination_and_reference(self):
        inputs = dict(gateway=("proof-not-copied", "private.fixture.invalid"),
                      runtime={"hosted_sites": {"read_token": "private-not-copied"}},
                      upstream="http://base:8891")
        self.assertIsNone(lane.normalize_sites_binding(legacy_policy=False, **inputs))
        live = lane.normalize_sites_binding(legacy_policy=None, **inputs)
        self.assertEqual(live, lane.SitesBinding("http://base:8891", "base/settings.json#hosted_sites"))
        self.assertNotIn("private-not-copied", repr(live))
        self.assertNotIn("proof-not-copied", repr(live))
        self.assertIsNone(lane.normalize_sites_binding(legacy_policy=None, **(inputs | {"gateway": None})))
        with self.assertRaises(ValueError):
            lane.normalize_sites_binding(legacy_policy=True, **(inputs | {"runtime": {}}))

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

    def test_gateway_only_guarded_config_is_private_and_test_only(self):
        import os
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as root:
            root = Path(root).resolve()
            config = root / 'manager.json'
            doc = {
                'test': {'base': {}, 'visual': {}},
                'test_lane': {
                    'base_browser_upstream': 'http://base-test:8891',
                    'visual_upstream': 'http://visual-test:8829',
                    'https_hostname': 'public-test.fixture.invalid',
                    'nginx_image': 'nginx@sha256:' + 'a'*64,
                    'host_bind_ip': '10.2.3.4',
                },
            }
            config.write_text(json.dumps(doc))
            config.chmod(0o600)
            base = root/'runtime-test/base'
            codex = base/'codex'
            codex.mkdir(parents=True, mode=0o700)
            settings = base/'settings.json'
            settings.write_text(json.dumps({'stage':'test','state_directory':'/state',
                                            'public_origin':'https://public-test.fixture.invalid'}))
            settings.chmod(0o600)
            tls = root/'runtime-test/ingress-tls'
            tls.mkdir()
            (tls/'chain.pem').write_text('fixture-chain')
            tls_key = tls/'key.pem'
            tls_key.write_text('fixture-serving-key')
            tls_key.chmod(0o600)
            marker = tls/'gateway-only'
            key = tls/'gateway-key'
            fake_key = '6789abcdef012345'*4
            actual_stat = Path.stat
            def stat_as_service(path, *args, **kwargs):
                s = actual_stat(path, *args, **kwargs)
                if path in (settings, codex, tls_key):
                    return SimpleNamespace(st_mode=s.st_mode, st_nlink=s.st_nlink,
                                           st_uid=101 if path == tls_key else 10000)
                return s
            with patch.object(Path, 'stat', stat_as_service):
                plain_overlay, plain = lane.render(config)
                self.assertNotIn('Gateway-Proof', plain)
                self.assertNotIn(lane.GATEWAY_TAG, plain)
                marker.write_text('1\n')
                marker.chmod(0o600)
                with self.assertRaises(ValueError):
                    lane.render(config)  # missing key cannot downgrade to legacy
                key.write_text(fake_key+'\n')
                key.chmod(0o644)
                with self.assertRaises(ValueError):
                    lane.render(config)
                key.chmod(0o600)
                key.write_text(fake_key+';\n')
                with self.assertRaises(ValueError):
                    lane.render(config)
                key.write_text(fake_key+'\n')
                overlay, ngx = lane.render(config)
                self.assertEqual(overlay['services']['manager']['volumes'],
                                 plain_overlay['services']['manager']['volumes'])
                self.assertEqual(overlay['services']['manager']['ports'],
                    [dict(target=8443, published='8443', host_ip='10.2.3.4', protocol='tcp')])
                self.assertNotIn(fake_key, json.dumps(overlay))
                self.assertIn('if ($host != public-test.fixture.invalid) { return 421; }', ngx)
                self.assertIn('if ($http_x_craft_gateway_proof != "'+fake_key+'") { return 403; }', ngx)
                self.assertEqual(ngx.count('proxy_set_header X-Craft-Gateway-Proof "";'), 4)
                self.assertEqual(ngx.count('proxy_pass_request_headers off;'), 4)
                for field in ('Cookie', 'Origin', 'Content-Type', 'X-CSRF-Token', 'Sec-Fetch-Site'):
                    var = field.lower().replace('-', '_')
                    self.assertEqual(ngx.count(f'proxy_set_header {field} $http_{var};'), 4)
                self.assertNotIn('add_header Set-Cookie', plain)
                self.assertEqual(ngx.count('add_header Set-Cookie'), 8)
                for path in ('/', '/api', '/api/', '/api/v1/'):
                    self.assertEqual(ngx.count(f'gv_session=; Path={path}; Max-Age=0'), 2)
                self.assertNotIn('gv_session=; Path=/api/v1; Max-Age=0', ngx)
                self.assertNotIn('Domain=', ngx)
                self.assertIn('location = /visual/ {', ngx)
                self.assertNotIn('X-Forwarded-', ngx)
                self.assertNotIn('proxy_set_header Authorization', ngx)
                private = tls/'gateway-origin-host'
                private.write_text('private-origin.fixture.invalid\n')
                private.chmod(0o600)
                _, split = lane.render(config)
                self.assertIn('if ($host != private-origin.fixture.invalid) { return 421; }', split)
                self.assertIn('server_name private-origin.fixture.invalid;', split)
                self.assertEqual(split.count('proxy_set_header Host public-test.fixture.invalid;'), 4)
                self.assertIn('if ($http_x_craft_gateway_proof != "'+fake_key+'") { return 403; }', split)
                self.assertEqual(split.count('proxy_set_header Origin $http_origin;'), 4)
                private.write_text('http://wrong.example.invalid\n')
                with self.assertRaises((ValueError, UnicodeError)):
                    lane.render(config)
                private.unlink()
                self.assertIn('location = /api/v1/admin { return 404; }', ngx)
                self.assertIn('location / { return 404; }', ngx)
                self.assertNotIn('memory-mcp-', ngx)
                settings_original = settings.read_text()
                settings_data = json.loads(settings_original)
                settings_data['hosted_sites'] = {'read_token':'a'*64,'effects_token':'b'*64}
                settings.write_text(json.dumps(settings_data))
                _, sites = lane.render(config)
                doc['test_lane']['hosted_sites_ingress'] = True
                config.write_text(json.dumps(doc))
                self.assertEqual(lane.render(config)[1], sites)
                doc['test_lane']['hosted_sites_ingress'] = False
                config.write_text(json.dumps(doc))
                self.assertEqual(lane.render(config)[1], ngx)
                doc['test_lane']['hosted_sites_ingress'] = 'false'
                config.write_text(json.dumps(doc))
                with self.assertRaises(ValueError):
                    lane.render(config)
                settings.write_text(settings_original)
                doc['test_lane']['hosted_sites_ingress'] = True
                config.write_text(json.dumps(doc))
                with self.assertRaisesRegex(ValueError, 'Hosted Sites ingress requires'):
                    lane.render(config)
                del doc['test_lane']['hosted_sites_ingress']
                config.write_text(json.dumps(doc))
                for part, cap in (('tools','read'),('effects','effects')):
                    route = 'location = /memory-mcp-test-'+part+' {'
                    self.assertEqual(sites.count(route),1)
                    block = sites.split(route,1)[1].split('proxy_buffering off;',1)[0]
                    self.assertIn('proxy_pass_request_headers off;',block)
                    self.assertIn('X-Memory-MCP-test-'+cap+'-Auth',block)
                    self.assertNotIn('proxy_set_header Cookie',block)
                    self.assertNotIn('Authorization',block)
                self.assertNotIn('/memory-mcp-prod-',sites)
                self.assertNotIn('a'*64,sites)
                self.assertNotIn('b'*64,sites)
                staged = root/'rendered.conf'
                staged.write_text(ngx)
                with patch.object(os, 'fchown') as owner:
                    lane.publish_ingress(config, staged)
                owner.assert_called_once()
                self.assertEqual(owner.call_args.args[1:], (101, -1))
                self.assertEqual(stat.S_IMODE((tls/'nginx.conf').stat().st_mode), 0o400)
                doc['test_lane'].pop('host_bind_ip')
                config.write_text(json.dumps(doc))
                with self.assertRaises(ValueError):
                    lane.render(config)
                with self.assertRaises(ValueError):
                    lane.gateway_key(tls, 'prod', '10.2.3.4')
                marker.unlink()
                key.unlink()
                with self.assertRaises(ValueError):
                    lane.gateway_key(tls, 'test', '10.2.3.4')

    def test_actual_lifecycle_cold_repeat_and_disable(self):
        code = Path(__file__).with_name('manager.sh').read_text()
        lifecycle = code.split('# Engine-owned TEST browser network.', 1)[1].split('wait "$daemon"',1)[0].split('\n',1)[1]
        harness = r'''set -eu
config=example-json
case_name=$1
state=$2
jq() {
    case "$*" in
        *'has("test_lane")'*) test "$case_name" != off && test "$case_name" != prod ;;
        *'has("prod_lane")'*) test "$case_name" = both || test "$case_name" = prod ;;
        *nginx_image*) printf 'nginx@sha256:%064d\n' 0 ;;
        *host_bind_ip*) if [ "$case_name" = bind ]; then echo '10.1.2.3'; fi ;;
        *) exit 90 ;;
    esac
}
ingress_identity() { echo verified-input; }
docker() {
    case "$1 $2" in
        'network inspect')
            test -f "$state/network-$ingress_stage" || return 1
            if [ "$#" -gt 3 ]; then echo 'bridge 1'; fi ;;
        'network create') touch "$state/network-$ingress_stage"; echo network ;;
        'container inspect') test -f "$state/container-$ingress_stage" ;;
        'inspect -f')
            case "$3" in
                *browser-input*) echo verified-input ;;
                *browser*) echo 1 ;;
                *Running*) echo true ;;
                *) exit 91 ;;
            esac ;;
        'run -d')
            touch "$state/container-$ingress_stage"
            printf '%s\n' "$@" >> "$state/runs" ;;
        'exec craft-owner-ingress-test'|'exec craft-owner-ingress-prod')
            test "$3 $4 $5" = 'nginx -t -q' ;;
        'rm -f')
            rm -f "$state/container-$ingress_stage" ;;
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
            self.assertFalse((state/'network-test').exists())
            run('local')
            first = (state/'runs').read_text()
            self.assertNotIn('--publish', first)
            self.assertNotIn('docker.sock', first)
            self.assertIn('craft-test-browser', first)
            self.assertIn('--cap-drop\nALL', first)
            run('local')
            self.assertEqual((state/'runs').read_text(), first)
            run('off')
            self.assertFalse((state/'container-test').exists())
            run('bind')
            self.assertIn('--publish\n8443:8443', (state/'runs').read_text()[len(first):])
            run('both')
            self.assertTrue((state/'container-prod').exists())
            self.assertIn('craft-prod-browser', (state/'runs').read_text())
            both = (state/'runs').read_text()
            run('both')
            self.assertEqual((state/'runs').read_text(), both)
            with self.assertRaises(subprocess.CalledProcessError):
                run('off')
            self.assertTrue((state/'container-prod').exists())


    def test_prod_renderer_separates_binds_routes_and_tokens(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root).resolve()
            config = root/'manager.json'
            owner_paths = {}
            cfg = {}
            for stage in ('test', 'prod'):
                base = root/f'runtime-{stage}'/'base'
                base.mkdir(parents=True)
                codex = base/'codex'
                codex.mkdir(mode=0o700)
                owner_paths[codex] = 10000
                settings = base/'settings.json'
                owner_paths[settings] = 10000
                settings.write_text(json.dumps({'stage':stage,'state_directory':'/state',
                    'public_origin':f'https://owner.{stage}.invalid','service':{
                        'capture_app_server_socket':'/run/craft-base-model/app-server.sock'}}))
                settings.chmod(0o600)
                tls = base.parent/'ingress-tls'
                tls.mkdir()
                (tls/'chain.pem').write_text('chain '+stage)
                key = tls/'key.pem'
                owner_paths[key] = 101
                key.write_text('key '+stage)
                key.chmod(0o600)
                if stage=='prod':
                    sock = codex/'app-server.sock'
                    sock.touch(mode=0o600)
                cfg[stage]={'base':{'ASSERTION_RUNTIME_PRIVATE_TOKEN':'private-'+stage}, 'visual':{}}
                cfg[stage+'_lane']={'https_hostname':f'owner.{stage}.invalid',
                    'nginx_image':'nginx@sha256:'+'a'*64,
                    'base_browser_upstream':f'http://base-{stage}:8891',
                    'visual_upstream':f'http://visual-{stage}:8829'}
            config.write_text(json.dumps(cfg))
            config.chmod(0o600)
            original_stat, original_lstat = Path.stat, Path.lstat
            def owned(statfn, path, uid, *a, **kw):
                from types import SimpleNamespace
                st=statfn(path,*a,**kw)
                if uid is None:
                    return st
                return SimpleNamespace(st_mode=st.st_mode,st_nlink=st.st_nlink,st_uid=uid,st_size=st.st_size,st_dev=st.st_dev,st_ino=st.st_ino)
            def fake_stat(path,*a,**kw):
                return owned(original_stat,path,owner_paths.get(path),*a,**kw)
            def fake_lstat(path,*a,**kw):
                out=owned(original_lstat,path,10000 if path==sock else None,*a,**kw)
                if path==sock:
                    out.st_mode = stat.S_IFSOCK | 0o600
                return out
            with patch.object(Path,'stat',fake_stat), patch.object(Path,'lstat',fake_lstat):
                test, test_ingress=lane.render(config)
                prod, prod_ingress=lane.render(config,'prod')
                self.assertNotIn('ports',prod['services']['manager'])
                self.assertNotIn('environment',test['services']['manager'])
                self.assertEqual(prod['services']['manager']['environment'],{'CRAFT_MANAGER_PROD_OPT_IN':'1'})
                self.assertTrue(all('/craft-runtime/prod/' in p['target'] and p['read_only']
                                    for p in prod['services']['manager']['volumes']))
                self.assertIn('listen 8444 ssl',prod_ingress)
                self.assertNotIn('add_header Set-Cookie',prod_ingress)
                self.assertNotIn('base-test',prod_ingress)
                self.assertIn('listen 8443 ssl',test_ingress)
                self.assertNotIn('base-prod',test_ingress)
                cfg['prod_lane']['https_hostname']=cfg['test_lane']['https_hostname']
                config.write_text(json.dumps(cfg))
                with self.assertRaisesRegex(ValueError,'overlaps TEST'):
                    lane.render(config,'prod')
                cfg['prod_lane']['https_hostname']='owner.prod.invalid'
                cfg['prod']['base']['ASSERTION_RUNTIME_PRIVATE_TOKEN']=cfg['test']['base']['ASSERTION_RUNTIME_PRIVATE_TOKEN']
                config.write_text(json.dumps(cfg))
                with self.assertRaisesRegex(ValueError,'share TEST Base secrets'):
                    lane.render(config,'prod')
                cfg['prod']['base']['ASSERTION_RUNTIME_PRIVATE_TOKEN']='private-prod'
                config.write_text(json.dumps(cfg))
                for stage in ('test','prod'):
                    cfg[stage+'_lane']['host_bind_ip']='10.2.3.4'
                    tls=root/f'runtime-{stage}'/'ingress-tls'
                    for nm,value in {'gateway-only':'1\n','gateway-key':('a' if stage=='test' else 'b')*64+'\n',
                                     'gateway-origin-host':'private.fixture.invalid\n'}.items():
                        p=tls/nm
                        p.write_text(value)
                        p.chmod(0o600)
                config.write_text(json.dumps(cfg))
                for stage,port in (('test',8443),('prod',8444)):
                    rendered,payload=lane.render(config,stage)
                    self.assertEqual(rendered['services']['manager']['ports'],
                                     [dict(target=port,published=str(port),host_ip='10.2.3.4',protocol='tcp')])
                    self.assertIn('server_name private.fixture.invalid;',payload)
                    self.assertIn(f'proxy_set_header Host owner.{stage}.invalid;',payload)
                for stage in ('test','prod'):
                    runtime = root / f'runtime-{stage}' / 'base' / 'settings.json'
                    settings_data = json.loads(runtime.read_text())
                    settings_data['hosted_sites'] = dict(read_token='a'*64, effects_token='b'*64)
                    runtime.write_text(json.dumps(settings_data))
                cfg['test_lane']['hosted_sites_ingress'] = False
                config.write_text(json.dumps(cfg))
                initial = {stage: lane.render(config, stage) for stage in ('test','prod')}
                self.assertNotIn('location = /memory-mcp-', initial['test'][1])
                self.assertEqual(initial['prod'][1].count('location = /memory-mcp-prod-'), 2)
                self.assertIn('proxy_set_header X-Memory-MCP-prod-read-Auth', initial['prod'][1])
                self.assertIn('proxy_set_header X-Memory-MCP-prod-effects-Auth', initial['prod'][1])
                self.assertIn('add_header Set-Cookie', initial['test'][1])
                self.assertNotIn('add_header Set-Cookie', initial['prod'][1])
                del cfg['test_lane']['hosted_sites_ingress']
                cfg['ingress_schema'] = 2
                cfg['test_lane']['sites_binding'] = None
                prod_binding = {'upstream': cfg['prod_lane']['base_browser_upstream'], 'auth_ref': lane.SITES_AUTH_REF}
                cfg['prod_lane']['sites_binding'] = prod_binding
                config.write_text(json.dumps(cfg))
                self.assertEqual({stage: lane.render(config, stage) for stage in ('test','prod')}, initial)
                for invalid in (True, False, {**prod_binding, 'upstream': 'http://base-test:8891'},
                                {**prod_binding, 'auth_ref': '/tmp/wrong-credential'}):
                    cfg['prod_lane']['sites_binding'] = invalid
                    config.write_text(json.dumps(cfg))
                    with self.assertRaisesRegex(ValueError, 'invalid lane settings'):
                        lane.render(config,'prod')
                cfg['prod_lane']['sites_binding'] = prod_binding
                cfg['test_lane']['hosted_sites_ingress'] = False
                config.write_text(json.dumps(cfg))
                with self.assertRaisesRegex(ValueError, 'mixed Manager ingress schema'):
                    lane.render(config)
                del cfg['test_lane']['hosted_sites_ingress']
                config.write_text(json.dumps(cfg))
                runtime = root / 'runtime-prod/base/settings.json'
                prior = json.loads(runtime.read_text())
                for invalid in ({'read_token':'a'*64, 'effects_token':'a'*64}, {}, {'read_token':'invalid'}):
                    runtime.write_text(json.dumps({**prior, 'hosted_sites': invalid}))
                    with self.assertRaisesRegex(ValueError, 'existing scoped credentials'):
                        lane.render(config,'prod')
                runtime.write_text(json.dumps(prior))
                cfg['native_gate'] = {'uid': 43501, 'gid': 43501, 'rendezvous': '/run/fixture/app-server.sock'}
                config.write_text(json.dumps(cfg))
                def admitted(_config, _cfg, stage):
                    return root/f'runtime-{stage}'/'base/manager-codex', root/'private-provider'
                with patch.object(lane.runpy, 'run_path', return_value={'host_inputs': admitted}):
                    for stage in ('test','prod'):
                        live, text = lane.render(config, stage)
                        mgr = live['services']['manager']
                        self.assertEqual(mgr['ports'], initial[stage][0]['services']['manager']['ports'])
                        self.assertEqual(text, initial[stage][1])
                        self.assertEqual([i['source'] for i in mgr['volumes'] if not i['read_only']],
                                         [str(root/f'runtime-{stage}'/'base/manager-codex')])
                        new = [i for i in mgr['volumes'] if i['target']=='/run/craft-native-provider']
                        self.assertEqual(len(new), 1)
                        self.assertTrue(new[0]['read_only'])
                del cfg['native_gate']
                config.write_text(json.dumps(cfg))
                secret=root/'runtime-prod'/'ingress-tls'/'gateway-key'
                secret.write_text('a'*64+'\n')
                with self.assertRaisesRegex(ValueError,'share TEST gateway proof'):
                    lane.render(config,'prod')
                secret.write_text('b'*64+'\n')
                sock.unlink()
                with self.assertRaisesRegex(ValueError,'socket-only'):
                    lane.render(config,'prod')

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
