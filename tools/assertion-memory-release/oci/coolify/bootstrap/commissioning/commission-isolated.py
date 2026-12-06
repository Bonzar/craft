"""One-shot commissioning for a disposable, fresh Coolify 4.7.10."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from playwright.sync_api import expect, sync_playwright

origin = "http://coolify:8080"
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
        try:
            body = json.load(error)
        except ValueError:
            return error.code, None
        errors = body.get("errors", {}) if isinstance(body, dict) else {}
        fields = sorted(set(errors) & {
            "name", "ip", "port", "user", "private_key_uuid", "server_role", "proxy_type",
            "instant_validate", "ssh_host_key",
        }) if isinstance(errors, dict) else []
        return error.code, fields


class ApiError(RuntimeError):
    pass


def api(path, token, payload=None):
    status, value = request(path, token, payload)
    if status not in (200, 201):
        raise ApiError(f'{path.split("/")[0]} HTTP {status}; fields={value or []}')
    return value


def ensure(items, name, create):
    matches = [item for item in items if item["name"] == name]
    if len(matches) > 1:
        raise ValueError("duplicate fixture resource")
    return matches[0] if matches else create()


def nested_target(admin):
    name = "Craft synthetic nested Docker"
    key = ensure(api("security/keys", admin), name, lambda: api("security/keys", admin, {
        "name": name, "private_key": Path("/commission-key/client").read_text(),
    }))
    host_key = " ".join(Path("/commission-key/host.pub").read_text().split()[:2])
    settings = {
        "name": name, "ip": "172.29.211.12", "port": 22225,
        "user": "root", "private_key_uuid": key["uuid"], "server_role": "both",
        "proxy_type": "none", "instant_validate": False, "ssh_host_key": host_key,
    }
    server = ensure(api("servers", admin), name, lambda: api("servers", admin, settings))
    path = "servers/" + server["uuid"]
    observed = api(path, admin)
    if observed["ip"] != settings["ip"] or int(observed["port"]) != settings["port"]:
        raise ValueError("Nested target address drift")
    fingerprint = base64.b64encode(hashlib.sha256(base64.b64decode(host_key.split()[1])).digest()).decode().rstrip("=")
    if observed["settings"]["ssh_host_key_fingerprints"] != [f"SHA256:{fingerprint} (ssh-ed25519)"]:
        raise ValueError("Nested target fingerprint drift")
    print("Nested server pin verified, requesting validation", flush=True)
    api(path + "/validate", admin, {"install": False})
    for attempt in range(35):
        state = api(path, admin)["settings"]
        if state.get("is_reachable") and state.get("is_usable"):
            return server
        time.sleep(2)
    raise RuntimeError("Nested target validation did not become ready")


def configure(admin):
    if os.environ.get("CRAFT_NESTED_TARGET") == "1":
        server = nested_target(admin)
    else:
        server, = api("servers", admin)
        if server.get("ip") not in {"localhost", "127.0.0.1", "host.docker.internal"}:
            raise ValueError("fresh local Coolify server required")
    images = json.loads(Path("hosted-webhook-release.json").read_text())
    if not images or not set(images) <= {"base", "visual"}:
        raise ValueError("unknown fixture product")
    selected = os.environ.get("CRAFT_FIXTURE_PRODUCT")
    if selected:
        images = {selected: images[selected]}
    failures = []
    deploy_target = None
    for role, image in images.items():
        if not re.fullmatch(r"docker[.]io/library/nginx@sha256:[0-9a-f]{64}", image):
            raise ValueError("unexpected synthetic image")
        for lane in ("test", "prod"):
            try:
                candidate = configure_target(admin, server["uuid"], role, lane, image)
                if candidate is not None:
                    deploy_target = candidate
            except Exception as error:
                failures.append(f"{role}-{lane}: {type(error).__name__}")
    if failures:
        raise RuntimeError(", ".join(failures))
    return deploy_target


def configure_target(admin, server_uuid, role, lane, image):
    name = f"craft-fixture-{role}-{lane}"
    project = ensure(api("projects", admin), name, lambda: api("projects", admin, {"name": name}))
    path = f"projects/{project['uuid']}/environments"
    ensure(api(path, admin), lane, lambda: api(path, admin, {"name": lane}))
    volume = f"{role}-{lane}-state"
    compose = "\n".join([
        "services:", f"  {role}:", f"    image: {image}",
        f"    volumes: [{volume}:/usr/share/nginx/html]",
        "volumes:", f"  {volume}: {{}}", "networks:", "  default:", "    internal: true",
        "",
    ])
    request = {
        "name": name, "project_uuid": project["uuid"], "environment_name": lane,
        "server_uuid": server_uuid, "instant_deploy": False,
        "docker_compose_raw": base64.b64encode(compose.encode()).decode(),
    }
    services = api("services", admin)
    fresh = not any(item["name"] == name for item in services)
    resource = ensure(services, name, lambda: api("services", admin, request))
    assert api("services/" + resource["uuid"], admin)["uuid"] == resource["uuid"]
    if os.environ.get("CRAFT_NESTED_TARGET") == "1":
        print(f"resource {name} {resource['uuid']}", flush=True)
    print(f"{role.upper()} {lane.upper()} fixture resource verified; separate volume declared", flush=True)
    if os.environ.get("CRAFT_NESTED_TARGET") == "1" and role == "base" and lane == "test" and fresh:
        return name, resource["uuid"]


def main():
    env = os.environ
    if not env["ROOT_USER_EMAIL"].endswith("@example.invalid"):
        raise SystemExit("Only synthetic administrator inputs are accepted")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--no-proxy-server"])
        page = browser.new_page()
        page.set_default_timeout(20000)

        def go(path):
            page.goto(origin + path, wait_until="domcontentloaded")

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
            else:
                assert not write.is_checked()
                form.locator("input[id^='permission-deploy-']").check()
                selected = form.locator("input[type=checkbox]:checked").evaluate_all(
                    "(checks) => checks.map(x => x.id).filter(id => id.startsWith('permission-'))")
                assert sorted(name.rsplit('-', 1)[0] for name in selected) == ['permission-deploy', 'permission-read']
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
            assert credential is None or request('services', credential)[0] == 401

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
            phase = "enable-api"
            go("/settings/advanced")
            toggle = page.locator('[id="is_api_enabled-trigger"]')
            if toggle.inner_text().strip() != "Enabled":
                toggle.click()
                page.get_by_role("option", name="Enabled", exact=True).filter(visible=True).click()
                expect(toggle).to_have_text("Enabled")
            phase = "configure-resources"
            description = "Craft isolated commissioning"
            go("/security/api-tokens")
            if page.locator(".data-table-row").filter(has_text=description).count():
                revoke(description, None)
            admin = issue(description)
            try:
                target = configure(admin)
            finally:
                revoke(description, admin)
            if target is not None:
                phase = "deploy-synthetic-base-test"
                name, uuid = target
                description = "Craft isolated test deployment"
                go('/security/api-tokens')
                if page.locator(".data-table-row").filter(has_text=description).count():
                    revoke(description, None)
                token = issue(description, service=name)
                try:
                    result = api("deploy", token, {"uuid": uuid, "force": False})
                    if not any(item.get("deployment_uuid") for item in result["deployments"]):
                        raise ValueError("Nested deployment was not accepted")
                    print("Coolify accepted the synthetic Base TEST deployment", flush=True)
                    for attempt in range(20):
                        state = api("services/" + uuid, token).get("status", "")
                        if state.split(":")[0] == "running":
                            print("Coolify service status is running", flush=True)
                            break
                        time.sleep(2)
                    else:
                        label = state.split(":")[0]
                        print("Coolify service polling ended in " + (
                            label if label in {"starting", "exited", "degraded", "stopped", "failed", "running"} else "unknown"
                        ), flush=True)

                finally:
                    revoke(description, token)

        except ApiError as error:
            raise SystemExit(f"Isolated commissioning failed in {phase}: {error}") from None
        except Exception as error:
            raise SystemExit(f"Isolated commissioning failed in {phase}: {type(error).__name__}") from None


if __name__ == "__main__":
    main()
