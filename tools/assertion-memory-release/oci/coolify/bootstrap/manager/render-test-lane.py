"""Render the opt-in TEST lane overlays; never copy private settings into output."""
from dataclasses import dataclass
import ipaddress
import json
import runpy
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import urlsplit

LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
PRIVATE = tuple(map(ipaddress.IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
FQDN = re.compile(rf'{LABEL}(?:\.{LABEL})+\Z')


def upstream(value, *, allow_verified_https):
    if type(value) is not str or not re.fullmatch(r'[a-z0-9.:/-]{1,280}', value):
        raise ValueError('invalid upstream')
    url = urlsplit(value)
    host = url.hostname or ''
    # No paths, trailing slash, user info, query, or control characters in generated directives.
    if not url.port or not 1 <= url.port <= 65535 or value != f'{url.scheme}://{host}:{url.port}':
        raise ValueError('expected exact upstream origin with port')
    if url.scheme == 'http':
        # Local trusted container DNS only, not a literal IP or relative hostname.
        if not re.fullmatch(LABEL, host) or not re.search('[a-z]', host) or host == 'localhost' or re.fullmatch('0x[0-9a-f]+', host):
            raise ValueError('expected one-label Docker alias')
    elif not (allow_verified_https and url.scheme == 'https' and FQDN.fullmatch(host)
              and re.search('[a-z]', host) and len(host) <= 253):
        raise ValueError('expected private named TLS endpoint or local Docker alias')
    return url


def unique(keys):
    result = {}
    for key, value in keys:
        if key in result:
            raise ValueError('duplicate manager setting')
        result[key] = value
    return result


def exact_path(path, *, directory, protected=False):
    if (not path.is_absolute() or path.resolve(strict=True) != path
            or re.search(r'[\x00-\x1f\x7f$]', str(path))):
        raise ValueError('expected canonical runtime path')
    pv = path.stat()
    if not (stat.S_ISDIR(pv.st_mode) if directory else stat.S_ISREG(pv.st_mode)):
        raise ValueError('wrong runtime file type')
    if directory:
        if pv.st_mode & 0o077 or pv.st_uid != 10000:
            raise ValueError('Codex directory must be private to Base')
    elif pv.st_nlink != 1 or pv.st_mode & (0o077 if protected else 0o022):
        raise ValueError('unprotected runtime file')
    return path


def pg_test_evidence_mounts(inputs):
    """Admit fixed TEST proof and verifier directories from the runtime owner."""
    bundles = {
        'release-proof': ('craft-oci-receipt.json', 'oci-manifest.json',
                          'receipt.bundle.jsonl', 'image.bundle.jsonl'),
        'release-trust': ('gh', 'trusted-root.jsonl'),
    }
    paths = [inputs / name for name in bundles]
    if not any(path.exists() or path.is_symlink() for path in paths):
        return []
    mounts = []
    for name, files in bundles.items():
        directory = inputs / name
        if (directory.resolve(strict=True) != directory
                or re.search(r'[\x00-\x1f\x7f$]', str(directory))):
            raise ValueError('expected canonical PostgreSQL TEST evidence path')
        meta = directory.stat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022 or not meta.st_mode & 0o001:
            raise ValueError('PostgreSQL TEST evidence directory must be protected')
        if {entry.name for entry in directory.iterdir()} != set(files):
            raise ValueError('incomplete or unexpected PostgreSQL TEST evidence')
        for name_in_bundle in files:
            path = directory / name_in_bundle
            meta = path.lstat()
            access = 0o005 if name_in_bundle == 'gh' else 0o004
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_nlink != 1
                    or meta.st_mode & 0o022 or meta.st_mode & access != access):
                raise ValueError('PostgreSQL TEST evidence file must be protected and readable by Base')
        mounts.append(dict(type='bind', source=str(directory),
                           target=f'/run/craft-runtime/test/base/{name}',
                           read_only=True, bind={'create_host_path': False}))
    return mounts


def stage_port(stage):
    if stage not in ('test', 'prod'):
        raise ValueError('invalid release stage')
    return 8443 if stage == 'test' else 8444


GATEWAY_TAG = '# craft-test-gateway-only\n'
PROD_GATEWAY_TAG = '# craft-prod-gateway-only\n'


def gateway_key(root, stage, bind_ip):
    marker = root / 'gateway-only'
    key = root / 'gateway-key'
    has_marker = marker.exists() or marker.is_symlink()
    has_key = key.exists() or key.is_symlink()
    origin = root / 'gateway-origin-host'
    has_origin = origin.exists() or origin.is_symlink()
    if not has_marker and not has_key and not has_origin:
        previous = root / 'nginx.conf'
        if previous.is_file() and not previous.is_symlink():
            with previous.open('rb') as stream:
                prefix = stream.read(max(len(GATEWAY_TAG),len(PROD_GATEWAY_TAG)))
                if any(prefix.startswith(tag.encode('ascii')) for tag in (GATEWAY_TAG,PROD_GATEWAY_TAG)):
                    raise ValueError('protected gateway lane cannot silently downgrade')
        return None
    if (stage not in ('test','prod') or root.parent.name != 'runtime-' + stage
            or bind_ip is None or not (has_marker and has_key) or (stage == 'prod' and not has_origin)):
        raise ValueError('gateway requires its own private bind and lane-specific inputs')

    def closed(path, limit):
        exact_path(path, directory=False, protected=True)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            meta = os.fstat(stream.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1
                    or meta.st_uid != os.geteuid() or stat.S_IMODE(meta.st_mode) not in (0o400, 0o600)):
                raise ValueError('expected protected gateway TEST input')
            return stream.read(limit + 1)

    if closed(marker, 2) != b'1\n':
        raise ValueError('expected exact gateway TEST opt-in')
    value = closed(key, 65)
    if not re.fullmatch(rb'[0-9a-f]{64}\n', value):
        raise ValueError('expected canonical gateway TEST key')
    origin_name = None
    if has_origin:
        raw = closed(origin, 254)
        if not raw.endswith(b'\n'):
            raise ValueError('expected canonical private gateway origin hostname')
        origin_name = raw[:-1].decode('ascii')
        if not FQDN.fullmatch(origin_name) or len(origin_name) > 253:
            raise ValueError('expected canonical private gateway origin hostname')
    return value[:-1].decode('ascii'), origin_name


SITES_AUTH_REF = "base/settings.json#hosted_sites"


def scoped_sites_credentials(runtime):
    tokens = runtime.get("hosted_sites")
    return (type(tokens) is dict and set(tokens) == {"read_token", "effects_token"}
            and all(type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) for value in tokens.values())
            and tokens["read_token"] != tokens["effects_token"]
            and "private_operations" not in runtime)


def read_base_settings(path):
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("oversized Base runtime config")
    return json.loads(raw, object_pairs_hook=unique)


def structurally_valid_sites_binding(binding, base_url):
    return (binding is None or
            (type(binding) is dict and set(binding) == {"upstream", "auth_ref"}
             and binding["upstream"] == base_url and binding["auth_ref"] == SITES_AUTH_REF))


def validate_ingress_schema(config):
    explicit = "ingress_schema" in config
    if explicit and (type(config["ingress_schema"]) is not int or config["ingress_schema"] != 2):
        raise ValueError("expected exact Manager ingress schema version 2")
    for stage in ("test", "prod"):
        lane = config.get(stage + "_lane")
        if lane is None:
            continue
        if (type(lane) is not dict or ("sites_binding" in lane) != explicit
                or (explicit and "hosted_sites_ingress" in lane)):
            raise ValueError("mixed Manager ingress schema or legacy Sites selector")


def equivalent_sites_migration(config, stage, legacy_lane, candidate_lane):
    """Rollback admits only representation changes with the same effective binding."""
    if "sites_binding" in legacy_lane or "sites_binding" not in candidate_lane:
        return False
    binding = candidate_lane["sites_binding"]
    url = legacy_lane.get("base_browser_upstream")
    policy = legacy_lane.get("hosted_sites_ingress")
    if ("hosted_sites_ingress" in candidate_lane or not structurally_valid_sites_binding(binding, url)
            or {k: v for k, v in legacy_lane.items() if k != "hosted_sites_ingress"}
                != {k: v for k, v in candidate_lane.items() if k != "sites_binding"}):
        return False
    if policy is False:
        return binding is None
    root = config.parent / ("runtime-" + stage)
    gateway = gateway_key(root / "ingress-tls", stage, legacy_lane.get("host_bind_ip"))
    runtime = read_base_settings(exact_path(root / "base/settings.json", directory=False, protected=True)) if gateway else {}
    if gateway and (runtime.get("stage") != stage or runtime.get("state_directory") != "/state"
                    or runtime.get("public_origin") != "https://" + legacy_lane.get("https_hostname", "")):
        return False
    was = normalize_sites_binding(legacy_policy=policy, gateway=gateway, runtime=runtime, upstream=url)
    if was is None:
        return binding is None
    return binding == {"upstream": was.upstream, "auth_ref": was.auth_ref} and scoped_sites_credentials(runtime)


@dataclass(frozen=True)
class SitesBinding:
    upstream: str
    auth_ref: str


def normalize_sites_binding(*, legacy_policy, gateway, runtime, upstream):
    """Resolve deployed legacy inputs without introducing a second config syntax."""
    configured = gateway is not None and "hosted_sites" in runtime
    if legacy_policy is True and not configured:
        raise ValueError("Hosted Sites ingress requires the protected gateway and configured Base capability")
    if not configured or legacy_policy is False:
        return None
    # This names the existing Base credential owner; never read or copy secrets
    # into the binding or use this ref to derive a new destination.
    return SitesBinding(upstream=upstream, auth_ref=SITES_AUTH_REF)


def render(config, stage='test'):
    port = stage_port(stage)
    config = exact_path(config, directory=False, protected=True)
    with config.open('rb') as stream:
        content = stream.read(131073)
    if len(content) > 131072:
        raise ValueError('oversized manager config')
    cfg = json.loads(content, object_pairs_hook=unique)
    validate_ingress_schema(cfg)
    if set(cfg.get(stage, {})) != {'base', 'visual'}:
        raise ValueError('TEST GitOps profiles required')
    lane = cfg.get(stage + '_lane')
    required = {'base_browser_upstream', 'visual_upstream', 'https_hostname', 'nginx_image'}
    optional = {'host_bind_ip', 'sites_binding'} | ({'hosted_sites_ingress'} if stage == 'test' else set())
    if (type(lane) is not dict or not required <= set(lane) <= required | optional
            or any(type(item) is not (bool if key == 'hosted_sites_ingress' else str)
                   for key, item in lane.items() if key != 'sites_binding')
            or ('sites_binding' in lane and ('hosted_sites_ingress' in lane
                or not structurally_valid_sites_binding(lane['sites_binding'], lane['base_browser_upstream'])))):
        raise ValueError('invalid lane settings')
    sites_policy = lane.get('hosted_sites_ingress')

    name = lane['https_hostname']
    if not isinstance(name, str) or len(name) > 253 or not FQDN.fullmatch(name) or not re.search('[a-z]', name):
        raise ValueError('expected explicit TEST HTTPS hostname')
    if not re.fullmatch(r'nginx@sha256:[0-9a-f]{64}', lane['nginx_image']):
        raise ValueError('expected pinned official nginx image')
    bind_ip = lane.get('host_bind_ip')
    if bind_ip is not None:
        ip = ipaddress.IPv4Address(bind_ip)
        if str(ip) != bind_ip or not any(n.network_address < ip < n.broadcast_address for n in PRIVATE):
            raise ValueError('expected an explicitly approved private host IP')
    base = upstream(lane['base_browser_upstream'], allow_verified_https=True)
    visual = upstream(lane['visual_upstream'], allow_verified_https=False)

    tls_root = config.parent / ('runtime-' + stage) / 'ingress-tls'
    gateway = gateway_key(tls_root, stage, bind_ip)
    ingress_name = name
    if stage == 'prod':
        # A separate lane cannot adopt the TEST hostname, routes, TLS key or
        # mounted model socket. Never render mounts for a shared endpoint.
        other = cfg.get('test_lane', {})
        test_hosts = {urlsplit(other.get(k, '')).hostname for k in ('base_browser_upstream','visual_upstream')}
        other_ip = other.get('host_bind_ip')
        other_gateway = gateway_key(config.parent/'runtime-test/ingress-tls','test',other_ip) if other else None
        if gateway is not None and other_gateway is not None and gateway[0] == other_gateway[0]:
            raise ValueError('PROD cannot share TEST gateway proof')
        if (name == other.get('https_hostname') or base.hostname == visual.hostname or
                (bind_ip is not None and bind_ip == other_ip and gateway is None and other_gateway is None) or
                {base.hostname, visual.hostname} & test_hosts):
            raise ValueError('PROD browser destination overlaps TEST')
        prod_root = config.parent / 'runtime-prod'
        test_root = config.parent / 'runtime-test'
        if (prod_root/'base/codex').exists() and (test_root/'base/codex').exists():
            if (prod_root/'base/codex').samefile(test_root/'base/codex'):
                raise ValueError('PROD cannot share TEST model directory')
            a,b = (p/'base/codex/app-server.sock' for p in (prod_root,test_root))
            if a.exists() and b.exists() and a.samefile(b):
                raise ValueError('PROD cannot share TEST model socket')
        creds = cfg.get('test', {}).get('base', {})
        for field in ('ASSERTION_RUNTIME_PRIVATE_TOKEN', 'ASSERTION_RUNTIME_OWNER_PASSWORD'):
            if field in creds and creds[field] == cfg[stage]['base'].get(field):
                raise ValueError('PROD cannot share TEST Base secrets')

    # Adjacent fixed paths are intentional: the input cannot select an arbitrary host mount.
    inputs = config.parent / ('runtime-' + stage) / 'base'
    base_config = exact_path(inputs / 'settings.json', directory=False, protected=True)
    if base_config.stat().st_uid != 10000:
        raise ValueError('Base runtime config must be readable by its service UID')
    managed = 'native_gate' in cfg
    old_codex = inputs / 'codex'
    if managed:
        layout = runpy.run_path(str(Path(__file__).with_name('native-gate-layout.py')))
        codex, provider_directory = layout['host_inputs'](config, cfg, stage)
    else:
        codex = exact_path(old_codex, directory=True)

    allowed = {'chain.pem', 'key.pem', 'nginx.conf', 'base-ca.pem',
               'gateway-only', 'gateway-key', 'gateway-origin-host'}
    if not {x.name for x in tls_root.iterdir()} <= allowed:
        raise ValueError('expected dedicated TLS bundle')
    runtime = {}
    if gateway is not None:
        runtime = read_base_settings(base_config)
        if (runtime.get('stage') != stage or runtime.get('state_directory') != '/state'
                or runtime.get('public_origin') != 'https://' + name):
            raise ValueError('gateway requires the same exact lane browser origin in Base')
    if 'sites_binding' in lane:
        configured_sites = lane['sites_binding']
        if configured_sites is not None and (gateway is None or not scoped_sites_credentials(runtime)):
            raise ValueError('explicit Sites binding needs the protected gateway and existing scoped credentials')
        sites_binding = SitesBinding(**configured_sites) if configured_sites is not None else None
    else:
        sites_binding = normalize_sites_binding(legacy_policy=sites_policy, gateway=gateway,
                                                runtime=runtime, upstream=base.geturl())
    exact_path(tls_root / 'chain.pem', directory=False)
    base_ca = tls_root / 'base-ca.pem'
    if base_ca.exists() or base_ca.is_symlink():
        if base.scheme != 'https':
            raise ValueError('Base CA requires a verified HTTPS upstream')
        exact_path(base_ca, directory=False)
        trusted_ca = '/run/craft-tls/base-ca.pem'
    else:
        trusted_ca = '/etc/ssl/certs/ca-certificates.crt'
    key = exact_path(tls_root / 'key.pem', directory=False, protected=True)
    if stage == 'prod':
        runtime = read_base_settings(base_config)
        model = runtime.get('service', {})
        if (runtime.get('stage') != 'prod' or runtime.get('state_directory') != '/state' or
                runtime.get('public_origin') != 'https://' + name or
                model.get('capture_app_server_socket') != '/run/craft-base-model/app-server.sock'):
            raise ValueError('PROD Base configuration does not match isolated runtime contract')
        if not managed:
            if {entry.name for entry in codex.iterdir()} != {'app-server.sock'}:
                raise ValueError('PROD requires a dedicated socket-only model directory')
            sock = codex / 'app-server.sock'
            meta = sock.lstat()
            if not stat.S_ISSOCK(meta.st_mode) or meta.st_uid != 10000 or stat.S_IMODE(meta.st_mode) != 0o600:
                raise ValueError('PROD requires a private native model socket')
        other_key = config.parent/'runtime-test/ingress-tls/key.pem'
        if other_key.exists():
            exact_path(other_key, directory=False, protected=True)
            if key.stat().st_size > 65536 or other_key.stat().st_size > 65536 or key.read_bytes() == other_key.read_bytes():
                raise ValueError('PROD cannot share TEST TLS key')
    if not key.stat().st_mode & stat.S_IRUSR or key.stat().st_uid != 101:
        raise ValueError('TLS key must be privately readable by nginx UID 101')
    mounts = []
    for source, target in (
        (base_config, f'/run/craft-runtime/{stage}/base/settings.json'),
        (codex, f'/run/craft-runtime/{stage}/base/codex'),
        (tls_root, f'/run/craft-runtime/{stage}/ingress-tls'),
    ):
        mounts.append(dict(type='bind', source=str(source), target=target,
                           read_only=not (managed and source == codex), bind={'create_host_path': False}))
    if managed:
        mounts.append(dict(type='bind', source=str(provider_directory), target='/run/craft-native-provider',
                           read_only=True, bind={'create_host_path': False}))
    if stage == 'test':
        mounts.extend(pg_test_evidence_mounts(inputs))
    manager = {'volumes': mounts}
    if bind_ip is not None:
        manager['ports'] = [dict(target=port, published=str(port) if gateway is not None else '443', host_ip=bind_ip, protocol='tcp')]
    if stage == 'prod':
        manager['environment'] = {'CRAFT_MANAGER_PROD_OPT_IN': '1'}
    overlay = dict(services={'manager': manager})

    # Scope the stock nginx listener to the configured TEST HTTPS vhost.
    headers = '''
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_redirect off;
'''
    gate = ''
    if gateway is not None:
        proof, private_name = gateway
        if private_name is not None:
            if private_name == name:
                raise ValueError('private origin hostname must differ from the public Web origin')
            ingress_name = private_name
            # The Gateway verifies TLS against HTTP Host. Only after exact
            # private Host and proof checks, supply the provisioned public
            # browser Host downstream. Origin stays byte-for-byte unchanged.
            headers = headers.replace('Host $http_host', 'Host ' + name)
        # A bearer proof identifies the selected Gateway configuration, not an owner.
        # Never relay the credential to either independent upstream.
        gate = (f'        if ($http_x_craft_gateway_proof != "{proof}") {{ return 403; }}\n'
                '        location = /api/v1/admin { return 404; }\n'
                '        location ^~ /api/v1/admin/ { return 404; }\n')
        headers += '        proxy_set_header X-Craft-Gateway-Proof "";\n'
        # Managed gateways can append transport or provider identity headers
        # even when the request template only names browser fields. Never
        # relay those extra headers to either app. The owner API rejects them.
        headers += '        proxy_pass_request_headers off;\n'
        for field in ('Cookie', 'Origin', 'Content-Type', 'X-CSRF-Token', 'Sec-Fetch-Site',
                      'Accept', 'Accept-Encoding', 'If-None-Match', 'Last-Event-ID', 'User-Agent'):
            var = field.lower().replace('-', '_')
            headers += f'        proxy_set_header {field} $http_{var};\n'
    tls = ''
    if base.scheme == 'https':
        tls = f'''
        proxy_ssl_server_name on;
        proxy_ssl_name {base.hostname};
        proxy_ssl_verify on;
        proxy_ssl_trusted_certificate {trusted_ca};
        proxy_ssl_verify_depth 3;
'''
    # Default response is a local 404; no management, control or MCP routes.
    # The current owner cookie belongs to /api/v1. Expire same-host legacy
    # cookies on the TEST landing page before browser JS calls the owner API.
    # Do not touch the live cookie, permit ambiguous cookies, or clear a domain.
    visual_headers = ''
    if stage == 'test' and gateway is not None:
        for path in ('/', '/api', '/api/', '/api/v1/'):
            visual_headers += ('        add_header Set-Cookie "gv_session=; Path=' + path
                               + '; Max-Age=0; Secure; HttpOnly; SameSite=Strict";\n')
    blocks = [('= /visual', visual.geturl(), visual_headers),
              ('= /visual/', visual.geturl(), visual_headers)] if visual_headers else [
                  ('= /visual', visual.geturl(), '')]
    blocks += [('^~ /visual/', visual.geturl(), ''), ('^~ /api/v1/', base.geturl(), tls)]
    locations = ''.join(f'location {match} {{\n        set $upstream {destination};\n'
                        f'        proxy_pass $upstream$request_uri;{headers}{extra}}}\n'
                        for match, destination, extra in blocks)
    if sites_binding is not None:
        # Same protected TLS/vhost as the existing gateway. Each new exact
        # POST forwards only its own bearer, never a browser cookie, the
        # generic MCP key, or the private gateway proof.
        for suffix, capability in (('tools', 'read'), ('effects', 'effects')):
            route = f'/memory-mcp-{stage}-{suffix}'
            header = f'X-Memory-MCP-{stage}-{capability}-Auth'
            variable = header.lower().replace('-', '_')
            locations += f'''location = {route} {{
        if ($request_method != POST) {{ return 404; }}
        client_max_body_size 100000;
        set $upstream {sites_binding.upstream};
        proxy_pass $upstream$request_uri;
        proxy_http_version 1.1;
        proxy_pass_request_headers off;
        proxy_set_header Host {name};
        proxy_set_header Connection "";
        proxy_set_header Content-Type $http_content_type;
        proxy_set_header Accept $http_accept;
        proxy_set_header {header} $http_{variable};
        proxy_buffering off;
        proxy_redirect off;
        {tls}
    }}
    '''
    ingress = f'''pid /tmp/nginx.pid;
error_log stderr warn;
events {{}}
http {{
    access_log off;
    resolver 127.0.0.11 valid=30s ipv6=off;
    client_body_temp_path /tmp/client_body;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
    server {{
        listen {port} ssl;
        server_name {ingress_name};
        ssl_certificate /run/craft-tls/chain.pem;
        ssl_certificate_key /run/craft-tls/key.pem;
        ssl_protocols TLSv1.2 TLSv1.3;
        if ($host != {ingress_name}) {{ return 421; }}
{gate}        location / {{ return 404; }}
        {locations}
    }}
}}
'''
    tag = GATEWAY_TAG if stage == 'test' else PROD_GATEWAY_TAG
    return overlay, (tag + ingress if gateway is not None else ingress)


def publish_ingress(config, source, stage='test'):
    stage_port(stage)
    destination = config.parent / ('runtime-' + stage) / 'ingress-tls' / 'nginx.conf'
    fd, pending = tempfile.mkstemp(prefix='.owner-https.', dir=destination.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            payload = source.read_bytes()
            if any(payload.startswith(tag.encode('ascii')) for tag in (GATEWAY_TAG,PROD_GATEWAY_TAG)):
                if not payload.startswith((GATEWAY_TAG if stage == 'test' else PROD_GATEWAY_TAG).encode('ascii')):
                    raise ValueError('gateway configuration must match the exact lane')
                # The nested nginx runs as UID 101. Do not expose its gateway
                # proof in a world-readable conf; manager root can still verify it.
                os.fchown(stream.fileno(), 101, -1)
                os.fchmod(stream.fileno(), 0o400)
            else:
                os.fchmod(stream.fileno(), 0o644)
            stream.write(payload)
        os.replace(pending, destination)
    finally:
        Path(pending).unlink(missing_ok=True)


def main():
    argv = sys.argv[1:]
    stage = 'test'
    if argv[:1] == ['--stage'] and len(argv) >= 2:
        stage, argv = argv[1], argv[2:]
    if len(argv) != 3:
        raise SystemExit('expected config path and two new output paths')
    try:
        stage_port(stage)
        if argv[0] == '--publish-ingress':
            publish_ingress(Path(argv[1]), Path(argv[2]), stage)
            return
        overlay, ingress = render(Path(argv[0]), stage)
        for path, content in ((argv[1], json.dumps(overlay)+'\n'), (argv[2], ingress)):
            if content.startswith((GATEWAY_TAG,PROD_GATEWAY_TAG)):
                with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                               'w', encoding='utf-8') as stream:
                    stream.write(content)
            else:
                with open(path, 'x', encoding='utf-8') as stream:
                    stream.write(content)
    except (ValueError, OSError, TypeError, AttributeError):
        raise SystemExit('TEST lane inputs rejected or inaccessible') from None


if __name__ == '__main__':
    main()
