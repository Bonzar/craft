"""Ephemeral Coolify UI and HTTP client. Credentials stay in memory or scratch."""
import base64
import hashlib
import json
import os
import re
import sys
import subprocess
import time
import traceback
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

mode, origin = sys.argv[1:]
opener = build_opener(ProxyHandler({}))
GIT_APP = os.environ.get("FIXTURE_GIT_APP") == "1"


def release_compose(manifest):
    canonical = Path(__file__).with_name("hosted-webhook-release.json")
    pinned = subprocess.check_output(
        ["git", "-C", str(canonical.parent), "show",
         os.environ["FIXTURE_SHA"] + ":tools/assertion-memory-release/oci/coolify/bootstrap/" + canonical.name]
    )
    candidate = manifest.read_bytes()
    if candidate != pinned:
        raise ValueError("Synthetic release manifest differs from pinned commit")
    images = json.loads(candidate)
    assert set(images) == {"base", "visual"} and len(set(images.values())) == 2
    assert all(re.fullmatch(r"docker\.io/library/nginx@sha256:[0-9a-f]{64}", ref)
               for ref in images.values())
    return "services:\n" + "".join(
        f"  proof-{name}:\n    image: {ref}\n" for name, ref in images.items()
    ) + "networks:\n  default:\n    internal: true\n"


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


def create_git_apps(project, server, admin):
    revision = os.environ["FIXTURE_GIT_SHA"]
    assert re.fullmatch(r"[a-f0-9]{40}", revision)
    names = ("Pinned Git allowed", "Pinned Git denied")
    return [api("applications/public", admin, {
        "name": name,
        "project_uuid": project["uuid"],
        "environment_name": "production",
        "server_uuid": server["uuid"],
        "git_repository": "https://github.com/Bonzar/craft.git",
        "git_branch": "codex/coolify-hosted-restore-smoke",
        "git_commit_sha": revision,
        "build_pack": "dockercompose",
        "docker_compose_location": "/tools/assertion-memory-release/oci/coolify/bootstrap/hosted-git-compose.yaml",
        "instant_deploy": False,
        "autogenerate_domain": False,
        "is_auto_deploy_enabled": False,
        "is_preview_deployments_enabled": False,
    })["uuid"] for name in names]



def resource_path():
    return "applications/" if GIT_APP else "services/"


def verify(settings):
    token = settings['token']
    permitted, denied = settings['allowed'], settings['denied']
    code, resource = request(resource_path() + permitted, token)
    assert code == 200 and resource['uuid'] == permitted
    excluded, _ = request(resource_path() + denied, token)
    assert excluded in (403, 404)
    unauth, _ = request(resource_path() + permitted, 'unauthenticated-fixture')
    assert unauth == 401
    print(f'Scoped resource GET {code}; sibling resource GET {excluded}; invalid bearer {unauth}', flush=True)


def commission():
    from playwright.sync_api import expect, sync_playwright

    env = dict(line.split('=', 1) for line in Path('platform.env').read_text().splitlines())
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ['HOSTED_CHROME'],
                                              args=['--no-proxy-server'])
        page = browser.new_page()
        page.set_default_timeout(20000)

        def go(path):
            page.goto(origin + path, wait_until='domcontentloaded')

        def issue(description, service=None, pin_writer=False):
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
            else:
                assert not write.is_checked()
                if pin_writer:
                    write.check()
                else:
                    form.locator("input[id^='permission-deploy-']").check()
                selected = form.locator("input[type=checkbox]:checked").evaluate_all(
                    "(checks) => checks.map(x => x.id).filter(id => id.startsWith('permission-'))")
                expected = ["permission-read", "permission-write"] if pin_writer else ["permission-deploy", "permission-read"]
                assert sorted(name.rsplit('-', 1)[0] for name in selected) == expected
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
            phase = 'enable-api'
            go('/settings/advanced')
            toggle = page.locator('[id="is_api_enabled-trigger"]')
            toggle.click()
            page.get_by_role('option', name='Enabled', exact=True).filter(visible=True).click()
            expect(toggle).to_have_text('Enabled')
            phase = 'create-synthetic-resources'
            description = 'Fixture setup only'
            admin = issue(description)
            phase = 'register-source-target'
            key = api('security/keys', admin, {
                'name': 'Disposable portable sidecar', 'description': 'Synthetic fixture only',
                'private_key': Path('ssh/client').read_text(),
            })
            host = Path('ssh/host.pub').read_text().split()[:2]
            fingerprint = base64.b64encode(hashlib.sha256(base64.b64decode(host[1])).digest()).decode().rstrip('=')
            server = api('servers', admin, {
                'name': 'Portable synthetic sidecar', 'ip': 'ssh-target', 'port': 22225,
                'user': 'root', 'private_key_uuid': key['uuid'], 'server_role': 'both',
                'proxy_type': 'none', 'instant_validate': False, 'ssh_host_key': ' '.join(host),
            })
            path = 'servers/' + server['uuid']
            config = api(path, admin)
            assert config['ip'] == 'ssh-target' and int(config['port']) == 22225
            assert config['settings']['ssh_host_key_fingerprints'] == [f'SHA256:{fingerprint} ({host[0]})']
            print('Source stored the Compose DNS name and the exact ED25519 pin', flush=True)
            phase = 'validate-source-target'
            api(path + '/validate', admin, {'install': False})
            for _ in range(35):
                settings = api(path, admin)['settings']
                if settings.get('is_reachable') and settings.get('is_usable'):
                    break
                time.sleep(2)
            else:
                raise RuntimeError('Source target validation did not reach ready')
            phase = 'create-scoped-fixture-services'
            project = api('projects', admin, {'name': 'Restore fixture'})
            ids = []
            image = os.environ['FIXTURE_IMAGE']
            compose = 'services:\n  proof:\n    image: ' + image + '\nnetworks:\n  default:\n    internal: true\n'
            if os.environ.get("FIXTURE_WEBHOOK") == "1":
                compose = release_compose(Path("release.json"))
            for name in (() if GIT_APP else ('Restore allowed', 'Restore denied')):
                service = api('services', admin, {
                    'name': name, 'project_uuid': project['uuid'], 'environment_name': 'production',
                    'server_uuid': server['uuid'], 'instant_deploy': False,
                    'docker_compose_raw': base64.b64encode(compose.encode()).decode(),
                })
                ids.append(service['uuid'])
            if GIT_APP:
                phase = "create-pinned-git-applications"
                ids = create_git_apps(project, server, admin)
            phase = 'scoped-token'
            token = issue('Restore resource only', 'Pinned Git allowed' if GIT_APP else 'Restore allowed')
            result = dict(token=token, allowed=ids[0], denied=ids[1], server=server['uuid'],
                          pin='SHA256:'+fingerprint)
            if GIT_APP:
                result["pin_token"] = issue("Private fixture pin writer", "Pinned Git allowed", pin_writer=True)
            verify(result)
            assert request('servers', token)[0] == 403
            phase = 'revoke-source-bootstrap-token'
            revoke(description, admin)
            assert request(path, admin)[0] == 401
            Path('receipt.json').write_text(json.dumps(result))
            print('Broad source credential revoked and returned 401; narrow credential cannot list servers', flush=True)
        except Exception as error:
            location = [frame.lineno for frame in traceback.extract_tb(error.__traceback__)
                        if frame.filename == __file__][-1]
            category = 'strict selector' if 'strict mode violation' in str(error) else type(error).__name__
            raise SystemExit(f'Synthetic source commissioning failed in {phase} at fixture line {location}: {category}') from None


if mode == "compose":
    print(release_compose(Path("release.json")), end="")
elif mode == "deployments":
    settings = json.loads(Path("receipt.json").read_text())
    status, result = request("deployments/applications/" + settings["allowed"] + "?take=10",
                             settings["token"])
    if status != 200:
        raise SystemExit(f"Scoped deployment history HTTP {status}")
    rows = result["deployments"]
    if not isinstance(rows, list) or len(rows) >= 10:
        raise SystemExit("Cannot reconcile an incomplete deployment history")
    print(json.dumps([{key: row[key] for key in ("deployment_uuid", "commit", "status")}
                      for row in rows], sort_keys=True))
elif mode == "pin":
    settings = json.loads(Path("receipt.json").read_text())
    allowed, denied, token = settings["allowed"], settings["denied"], settings["pin_token"]
    revision = os.environ["FIXTURE_DEPLOY_REV"]
    assert re.fullmatch(r"[a-f0-9]{40}", revision)
    excluded, _ = request("applications/" + denied, token)
    assert excluded == 404
    payload = {"git_commit_sha": revision, "instant_deploy": False}
    denied_patch, _ = request("applications/" + denied, token, payload, "PATCH")
    assert denied_patch == 404
    status, _ = request("applications/" + allowed, token, payload, "PATCH")
    if status != 200:
        raise SystemExit(f"Application-scoped private pin PATCH HTTP {status}")
    print(f"Private pin PATCH HTTP {status}; sibling GET/PATCH HTTP 404", flush=True)
elif mode == 'prepare':
    commission()
elif mode == 'start':
    settings = json.loads(Path('receipt.json').read_text())
    verify(settings)
    assert request('servers',settings['token'])[0] == 403
    if GIT_APP:
        token = settings["token"]
        allowed, denied = settings["allowed"], settings["denied"]
        status, _ = request("applications/" + allowed, token,
                            {"git_commit_sha": os.environ["FIXTURE_DEPLOY_REV"]}, "PATCH")
        assert status in (403, 404)
        print(f"Deploy credential pin PATCH denied HTTP {status}", flush=True)
        denied_status, _ = request("deploy", token, {"uuid": denied, "force": False})
        assert denied_status in (403, 404)
        print(f"Sibling Application webhook HTTP {denied_status}", flush=True)
        status, result = request("deploy", token, {"uuid": allowed, "force": False})
        if status != 200:
            raise SystemExit(f"Pinned Git Application webhook HTTP {status}")
        deployments = result["deployments"]
        assert len(deployments) == 1 and deployments[0]["resource_uuid"] == allowed
        deployment_uuid = deployments[0]["deployment_uuid"]
        assert re.fullmatch(r"[a-z0-9]{20,32}", deployment_uuid)
        Path("deployment.uuid").write_text(deployment_uuid)
        print("Pinned Git Application deployment queued", flush=True)
    elif os.environ.get("FIXTURE_WEBHOOK") == "1":
        permitted, denied, token = settings["allowed"], settings["denied"], settings["token"]
        changed = Path("release.json").read_text().replace("7fc0", "0fc0")
        Path("release-wrong.json").write_text(changed)
        try:
            release_compose(Path("release-wrong.json"))
        except ValueError:
            print("Mismatched release digest rejected before webhook", flush=True)
        else:
            raise AssertionError("Wrong release digest accepted")
        denied_status, denial = request("deploy", token, {"uuid": denied, "force": False})
        print(f"Sibling resource webhook HTTP {denied_status}", flush=True)
        if denied_status == 200:
            messages = (denial or {}).get("deployments", [])
            assert len(messages) == 1 and messages[0]["resource_uuid"] == denied
            assert "Unauthorized" in messages[0]["message"] and not messages[0].get("deployment_uuid")
        else:
            assert denied_status in (403, 404)
        status, _ = request("deploy", token, {"uuid": permitted, "force": False})
    else:
        status, _ = request('services/'+settings['allowed']+'/start',settings['token'],{})
    if status != 200:
        raise SystemExit(f'Scoped pinned Service start HTTP {status}')
    Path('deploy.uuid').write_text(allowed if GIT_APP else settings['allowed'])
    print('Receiver accepted one deployment using only the restored resource-scoped token',flush=True)
elif mode == 'verify':
    settings = json.loads(Path('receipt.json').read_text())
    verify(settings)

else:
    raise SystemExit('Unknown fixture phase')
