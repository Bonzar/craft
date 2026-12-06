"""Ephemeral Coolify UI and HTTP client. Credentials stay in memory or scratch."""
import base64
import hashlib
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

mode, origin = sys.argv[1:]
opener = build_opener(ProxyHandler({}))


def request(path, token, payload=None, method=None):
    req = Request(origin + '/api/v1/' + path,
                  None if payload is None else json.dumps(payload).encode(),
                  {'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
                   'Content-Type': 'application/json'}, method=method)
    try:
        with opener.open(req, timeout=15) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, None


def api(path, token, payload=None):
    status, value = request(path, token, payload)
    if status not in (200, 201):
        raise RuntimeError(f'{path.split("/")[0]} HTTP {status}')
    return value


def verify(settings):
    token = settings['token']
    permitted, denied = settings['allowed'], settings['denied']
    code, resource = request('services/' + permitted, token)
    assert code == 200 and resource['uuid'] == permitted
    excluded, _ = request('services/' + denied, token)
    assert excluded in (403, 404)
    unauth, _ = request('services/' + permitted, 'unauthenticated-fixture')
    assert unauth == 401
    print(f'Scoped Service GET {code}; sibling Service GET {excluded}; invalid bearer {unauth}', flush=True)


def commission(deploy=False):
    from playwright.sync_api import expect, sync_playwright

    env = dict(line.split('=', 1) for line in Path('platform.env').read_text().splitlines())
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ['HOSTED_CHROME'],
                                              args=['--no-proxy-server'])
        page = browser.new_page()
        page.set_default_timeout(20000)

        def go(path):
            page.goto(origin + path, wait_until='domcontentloaded')

        def issue(description, service=None):
            go('/security/api-tokens')
            page.get_by_role('button', name='New token').click()
            form = page.locator('#api-token-create-form')
            form.locator("input[name='form.description']").fill(description)
            form.locator('[id="form.expiresInDays-trigger"]').click()
            form.get_by_role('option', name='7 days', exact=True).click()
            form.locator('[x-ref="permissionsTrigger"]').click()
            write = form.locator("input[id^='permission-write-']")
            if service is None:
                write.check()
                if deploy:
                    form.locator("input[id^='permission-deploy-']").check()
            else:
                assert not write.is_checked()
                selected = form.locator("input[type=checkbox]:checked").evaluate_all(
                    "(checks) => checks.map(x => x.id).filter(id => id.startsWith('permission-'))")
                assert len(selected) == 1 and re.fullmatch(r'permission-read-[a-z0-9]+', selected[0])
            form.locator('[x-ref="permissionsTrigger"]').click()
            if service is not None:
                form.locator('[id="form.scopeMode-trigger"]').click()
                form.get_by_role('option', name='Selected projects, environments, or resources').click()
                form.locator('[id="form.selectedScopes-trigger"]').click()
                option = form.get_by_role('option').filter(has_text=re.compile(r'/\s*' + re.escape(service) + r'\s*$')).filter(visible=True)
                expect(option).to_have_count(1)
                option.click()
                expect(form.get_by_role('button', name=re.compile('^Remove .*' + re.escape(service) + '$'))).to_be_visible()
                assert form.get_by_role('button', name=re.compile('^Remove ')).count() == 1
            page.get_by_role('button', name='Create token', exact=True).filter(visible=True).click()
            issued = page.locator('input[readonly][\\:value="issuedToken"]:visible')
            expect(issued).to_be_visible()
            token = issued.input_value()
            assert re.fullmatch(r'\d+\|[A-Za-z0-9_-]+', token)
            return token

        def revoke(description, credential):
            go('/security/api-tokens')
            row = page.locator('.data-table-row').filter(has_text=description)
            row.get_by_role('button', name='Token actions').click()
            row.get_by_text('Revoke', exact=True).click()
            if page.get_by_role('button', name='Continue', exact=True).filter(visible=True).count():
                page.get_by_role('button', name='Continue', exact=True).filter(visible=True).click()
            dialog = page.get_by_role('button', name='Revoke token', exact=True).filter(visible=True)
            page.locator('input[x-model="userConfirmationText"]:visible').fill(description)
            dialog.click()
            expect(row).to_have_count(0)
            assert request('projects', credential)[0] == 401

        phase = 'login'
        try:
            go('/login')
            page.locator('input[type=email]').fill(env['ROOT_USER_EMAIL'])
            page.locator('input[type=password]').fill(env['ROOT_USER_PASSWORD'])
            page.locator('button[type=submit]').first.click()
            page.wait_for_url(lambda url: '/login' not in url, wait_until='commit')
            if '/onboarding' in page.url:
                page.get_by_role('button', name='Skip setup', exact=True).filter(visible=True).first.click()
                page.wait_for_url(lambda url: '/onboarding' not in url, wait_until='commit')
            if deploy:
                phase = 'runner-target-registration'
                description = 'Disposable sidecar commission'
                credential = issue(description)
                target = json.loads(Path('target.json').read_text())
                receipt = Path('deploy.json')
                host = Path('ssh/host.pub').read_text().split()[:2]
                fingerprint = base64.b64encode(hashlib.sha256(base64.b64decode(host[1])).digest()).decode().rstrip('=')
                servers = [x for x in api('servers', credential) if x['name']=='Disposable sidecar Docker']
                services = [x for x in api('services', credential) if x['name']=='Hosted pinned digest fixture']
                if receipt.exists():
                    previous = json.loads(receipt.read_text())
                    server, = servers
                    service, = services
                    assert (server['uuid'],service['uuid']) == (previous['server'],previous['service'])
                else:
                    assert not servers and not services
                    key = api('security/keys', credential, {
                        'name': 'Disposable sidecar key', 'description': 'Synthetic fixture only',
                        'private_key': Path('ssh/client').read_text(),
                    })
                    server = api('servers', credential, {
                        'name': 'Disposable sidecar Docker', 'ip': target['ip'], 'port': 22225,
                        'user': 'root', 'private_key_uuid': key['uuid'], 'server_role': 'both',
                        'proxy_type': 'none', 'instant_validate': False, 'ssh_host_key': ' '.join(host),
                    })
                path = 'servers/' + server['uuid']
                config = api(path, credential)
                assert config['ip'] == target['ip'] and int(config['port']) == 22225
                assert config['settings']['ssh_host_key_fingerprints'] == [f'SHA256:{fingerprint} ({host[0]})']
                if receipt.exists():
                    revoke(description, credential)
                    print('Repeat: exactly one sidecar target and one fixture Service; both UUIDs unchanged', flush=True)
                    return
                phase = 'sidecar-target-validation'
                api(path + '/validate', credential, {'install': False})
                for _ in range(30):
                    info = api(path, credential).get('settings') or {}
                    if info.get('is_reachable') and info.get('is_usable'):
                        break
                    time.sleep(2)
                else:
                    state = api(path, credential).get('settings') or {}
                    print('Sidecar validation reached=' + str(bool(state.get('is_reachable'))) +
                          ' usable=' + str(bool(state.get('is_usable'))), flush=True)
                    raise RuntimeError('Sidecar validation did not reach ready')
                print('Pinned sidecar target validated without Docker install', flush=True)
                phase = 'sidecar-target-deploy'
                project = api('projects', credential, {'name': 'Disposable Docker target proof'})
                compose = 'services:\n  proof:\n    image: ' + target['image'] + '\nnetworks:\n  default:\n    internal: true\n'
                service = api('services', credential, {
                    'name': 'Hosted pinned digest fixture', 'project_uuid': project['uuid'],
                    'environment_name': 'production', 'server_uuid': server['uuid'],
                    'instant_deploy': False, 'docker_compose_raw': base64.b64encode(compose.encode()).decode(),
                })
                uuid = service['uuid']
                assert re.fullmatch(r'[a-z0-9]{20,32}', uuid)
                receipt.write_text(json.dumps(dict(server=server['uuid'],service=uuid)))
                Path('deploy.uuid').write_text(uuid)
                api('services/' + uuid + '/start', credential, {})
                revoke(description, credential)
                print('Coolify accepted one synthetic digest deployment; setup token revoked', flush=True)
                return
            phase = 'enable-api'
            go('/settings/advanced')
            toggle = page.locator('[id="is_api_enabled-trigger"]')
            toggle.click()
            page.get_by_role('option', name='Enabled', exact=True).filter(visible=True).click()
            expect(toggle).to_have_text('Enabled')
            phase = 'create-synthetic-resources'
            description = 'Fixture setup only'
            admin = issue(description)
            server, = api('servers', admin)
            project = api('projects', admin, {'name': 'Restore fixture'})
            ids = []
            compose = 'services:\n  placeholder:\n    image: docker.io/library/nginx:alpine\n'
            for name in ('Restore allowed', 'Restore denied'):
                service = api('services', admin, {
                    'name': name, 'project_uuid': project['uuid'], 'environment_name': 'production',
                    'server_uuid': server['uuid'], 'instant_deploy': False,
                    'docker_compose_raw': base64.b64encode(compose.encode()).decode(),
                })
                ids.append(service['uuid'])
            phase = 'scoped-token'
            token = issue('Restore read only', 'Restore allowed')
            result = dict(token=token, allowed=ids[0], denied=ids[1])
            verify(result)
            phase = 'revoke-synthetic-setup-token'
            revoke(description, admin)
            Path('receipt.json').write_text(json.dumps(result))
            print('Source scoped credential proved; setup credential revoked', flush=True)
        except Exception as error:
            location = [frame.lineno for frame in traceback.extract_tb(error.__traceback__)
                        if frame.filename == __file__][-1]
            category = 'strict selector' if 'strict mode violation' in str(error) else type(error).__name__
            raise SystemExit(f'Synthetic source commissioning failed in {phase} at fixture line {location}: {category}') from None


if mode == 'prepare':
    commission()
elif mode == 'deploy':
    commission(deploy=True)
elif mode == 'verify':
    verify(json.loads(Path('receipt.json').read_text()))
else:
    raise SystemExit('Unknown fixture phase')
