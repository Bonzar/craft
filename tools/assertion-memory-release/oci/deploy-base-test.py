"""One fixed Coolify Base TEST rollout. Never uses the publishing credential."""
import json
import os
import re
import secrets
import ssl
import sys
import tempfile
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlencode, urlsplit
from urllib.request import (
    HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener,
)

IMAGE = r'ghcr\.io/bonzar/assertion-memory@sha256:[a-f0-9]{64}'
TAG = r'assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+'
UUID = r'[a-z0-9][a-z0-9-]{15,63}'
GEN = r'[A-Za-z0-9_-]{1,128}'


class Refused(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def origin(value):
    p = urlsplit(value)
    require(p.scheme == 'https' and bool(p.hostname) and p.netloc == p.hostname
            and not (p.path or p.query or p.fragment)
            and matches(r'[a-z0-9.-]+\.[a-z0-9-]+', p.hostname),
            'invalid HTTPS ingress origin')
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def transport(tls, url, method, path, *, token=None, body=None):
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=tls), NoRedirect())
    headers = {'Accept': 'application/json'}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    with opener.open(Request(url + path, method=method, headers=headers, data=data), timeout=5) as response:
        payload = response.read(65_537)
        require(len(payload) <= 65_536, 'ingress response too large')
        # Mutation receipts are not identity evidence and need not be parsed.
        return json.loads(payload) if method == 'GET' else None


def deploy(api, observer, *, service, env_uuid, image, source, tag,
           now=monotonic, delay=sleep, nonce=lambda: secrets.token_hex(24)):
    require(matches(UUID, service) and matches(UUID, env_uuid), 'invalid TEST pin')
    require(matches(IMAGE, image) and matches(r'[a-f0-9]{40}', source) and matches(TAG, tag),
            'invalid finalized Base identity')
    endpoint = '/api/v1/services/' + service

    def observe():
        challenge = nonce()
        response = observer('/v1/craft-test/observe?' + urlencode(
            {'service_uuid': service, 'challenge': challenge}))
        require(response['service_uuid'] == service and response['challenge'] == challenge
                and response['lane'] == 'test' and response['product'] == 'base'
                and response['env_uuid'] == env_uuid
                and response['capabilities']['base_only_service'] is True
                and response['capabilities']['control_env_readback'] is True
                and response['capabilities']['docker_observation'] is True
                and response['capabilities']['key_bound_mutations'] is True
                and matches(GEN, response['visual_generation']), 'TEST observer did not admit target')
        phase = response['observation']
        require(phase in ('healthy', 'stopped', 'transient')
                and matches(IMAGE, response['configured']['base']), 'invalid TEST observer state')
        actual = response['runtime']['base']
        if phase == 'healthy':
            require(matches(GEN, response['generation']) and matches(IMAGE, actual['image'])
                    and matches(r'[a-f0-9]{40}', actual['source_sha']) and matches(TAG, actual['release_tag'])
                    and response['checks']['base_health'] == 200
                    and response['checks']['base_unauthenticated'] == 401
                    and response['checks']['base_authenticated'] == 200
                    and response['checks']['mcp_publication'] is False,
                    'invalid healthy TEST observation')
        else:
            require(response['generation'] is None and actual is None and response['checks'] is None,
                    'invalid incomplete TEST observation')
        return response

    def status(*, after_dispatch=False):
        metadata = api('GET', endpoint)
        require(metadata['uuid'] == service, 'Coolify target identity mismatch')
        value = metadata['status'].split(':', 1)[0]
        allowed = ('running', 'exited', 'stopped')
        if after_dispatch:
            allowed += ('queued', 'starting', 'restarting')
        require(value in allowed, 'unexpected TEST service state')
        return value

    def healthy(observed):
        run = observed['runtime']['base']
        checks = observed['checks']
        return (run['image'] == image and run['source_sha'] == source and run['release_tag'] == tag
                and checks['base_health'] == 200 and checks['base_unauthenticated'] == 401
                and checks['base_authenticated'] == 200 and checks['mcp_publication'] is False)

    initial = observe()
    state = status()
    generation = initial['generation']
    visual = initial['visual_generation']
    previous = initial['configured']['base']
    expected_initial = 'healthy' if state == 'running' else 'stopped'
    require(initial['observation'] == expected_initial, 'TEST is already transitioning or inconsistent')
    if state == 'running':
        require(initial['runtime']['base']['image'] == previous,
                'previous TEST rollout has an unresolved configured/runtime mismatch')
        if previous == image:
            require(healthy(initial), 'exact running TEST image failed readiness; refusing blind restart')
            return generation
    if previous != image:
        api('PATCH', endpoint + '/envs', {'key': 'BASE_IMAGE', 'value': image})
    configured = observe()
    require(configured['observation'] == expected_initial and configured['generation'] == generation
            and configured['visual_generation'] == visual and configured['configured']['base'] == image
            and status() == state, 'TEST image readback or generation changed before stop/start')
    route = '/restart?latest=true' if state == 'running' else '/start'
    # Never retry this request, and never retry a PATCH with unknown outcome.
    api('POST', endpoint + route)
    deadline = now() + 180
    while now() < deadline:
        observed = observe()
        require(observed['visual_generation'] == visual and observed['configured']['base'] == image,
                'TEST configuration or separate Visual changed after dispatch')
        if observed['observation'] == 'healthy' and observed['generation'] != generation:
            require(healthy(observed), 'new TEST generation has the wrong release identity')
            if status(after_dispatch=True) == 'running':
                return observed['generation']
        delay(3)
    raise Refused('TEST runtime readiness deadline expired')


def main():
    e = os.environ
    stage = 'TEST configuration'
    try:
        require(e.get('GITHUB_REPOSITORY') == 'Bonzar/craft', 'unexpected repository')
        api_url, observer_url = origin(e['COOLIFY_TEST_ORIGIN']), origin(e['COOLIFY_TEST_OBSERVER_ORIGIN'])
        require(api_url != observer_url, 'TEST observer must use separate ingress')
        token = e['COOLIFY_TEST_TOKEN']
        require(token and '\r' not in token and '\n' not in token, 'invalid TEST credential shape')
        tls = ssl.create_default_context(cadata=e['COOLIFY_TEST_SERVER_CA'])
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        with tempfile.TemporaryDirectory() as secure:
            for name, value in (('cert', e['COOLIFY_TEST_CLIENT_CERT']), ('key', e['COOLIFY_TEST_CLIENT_KEY'])):
                p = Path(secure) / name
                with os.fdopen(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
                    stream.write(value)
            tls.load_cert_chain(Path(secure) / 'cert', Path(secure) / 'key')
            stage = 'TEST admission / update / runtime observation'
            deploy(lambda m, p, b=None: transport(tls, api_url, m, p, token=token, body=b),
                   lambda p: transport(tls, observer_url, 'GET', p),
                   service=e['COOLIFY_TEST_SERVICE_UUID'], env_uuid=e['COOLIFY_TEST_BASE_ENV_UUID'],
                   image=e['IMAGE'], source=e['SOURCE_SHA'], tag=e['RELEASE_TAG'])
    except Refused as exc:
        print(f'{stage}: {exc}', file=sys.stderr)
        return 1
    except Exception:
        print(f'{stage}: required input or transport failed; reconcile any unknown mutation before retry', file=sys.stderr)
        return 1
    print('Base TEST running exact verified release digest; API health and authorization confirmed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
