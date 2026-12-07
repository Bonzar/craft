"""Provision only the private Base TEST backend, never a workload."""
import json
import os
from pathlib import Path
import re
import ssl
import stat
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

INPUT = Path("/run/craft/input.json")
BOOT = Path("/run/craft/bootstrap")
MIN_FREE = 2 * 1024 ** 3
PRODUCTS = ("base", "visual")


def product_name():
    product = os.environ.get("CRAFT_PORTAINER_PRODUCT", "base")
    require(product in PRODUCTS, "Unsupported Portainer TEST product")
    return product
FIELDS = {"admin_password", "release_password", "server_chain", "server_key", "server_ca"}


class SetupError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise SetupError(message)


def inputs():
    fd = os.open(INPUT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_uid == os.geteuid(), "Expected an operator-owned mode-0600 input")
        value = json.load(source)
    require(set(value) == FIELDS and all(isinstance(item, str) and item for item in value.values()),
            "Invalid Base TEST bootstrap fields")
    require(all(re.fullmatch(r"[!-~]{20,72}", value[key]) for key in ("admin_password", "release_password"))
            and value["admin_password"] != value["release_password"], "Separate protected passwords required")
    return value


def verify_engine_store(store, product):
    marker = store / ".craft-portainer-test-product"
    owner = f"craft-portainer-{product}-test/engine-data:v1\n"
    if not os.path.lexists(marker):
        require(not any(store.iterdir()), "Nonempty unowned TEST engine store requires explicit migration")
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as output:
            output.write(owner)
        return
    fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_uid == os.geteuid() and source.read(len(owner) + 1) == owner,
                "Invalid TEST engine ownership marker")


def stage(value, product):
    engine_store = Path("/check-engine")
    space = os.statvfs(engine_store)
    require(space.f_bavail * space.f_frsize >= MIN_FREE, "Base TEST engine store below 2 GiB free")
    verify_engine_store(engine_store, product)
    for name, key in (("admin", "admin_password"), ("tls.crt", "server_chain"), ("tls.key", "server_key")):
        target = BOOT / name
        if target.exists():
            require(target.read_text() == value[key], "Bootstrap material differs; explicit rotation required")
            continue
        with open(target, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as output:
            output.write(value[key])
    print(json.dumps({f"{product}_test_storage": "validated"}))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Api:
    def __init__(self, ca, product):
        self.origin = f"https://portainer-{product}-test:9443/api"
        from urllib.request import HTTPSHandler
        self.opener = build_opener(
            ProxyHandler({}), NoRedirect(), HTTPSHandler(context=ssl.create_default_context(cadata=ca)),
        )

    def call(self, path, *, method="GET", data=None, token=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        request = Request(self.origin + path, None if data is None else json.dumps(data).encode(),
                          headers, method=method)
        try:
            with self.opener.open(request, timeout=8) as response:
                raw = response.read()
                return json.loads(raw) if raw else None
        except HTTPError as error:
            raise SetupError(f"Private Portainer API rejected {method}: HTTP {error.code}") from None

    def login(self, username, password):
        return self.call("/auth", method="POST", data={"Username": username, "Password": password})["jwt"]


def verify_registry_manifest(api, endpoint, token, image):
    require(re.fullmatch(r"ghcr\.io/bonzar/assertion-memory@sha256:[0-9a-f]{64}", image),
            "Expected a pinned Base release manifest")
    descriptor = api.call(f"/endpoints/{endpoint}/docker/distribution/{image}/json",
                          token=token)["Descriptor"]
    require(descriptor["digest"] == image.split("@", 1)[1],
            "Registry descriptor does not match the Base TEST manifest")


def provision(api, value, image, product="base"):
    require(product in PRODUCTS, "Unsupported Portainer TEST product")
    stack_name = f"r1260097465-{product}-test"
    release_user = f"craft-{product}-test-release"
    for attempt in range(24):
        try:
            admin = api.login("admin", value["admin_password"])
            break
        except URLError as error:
            if attempt == 23 or isinstance(error.reason, ssl.SSLError):
                raise
            time.sleep(2)
    endpoints = api.call("/endpoints", token=admin)
    require(len(endpoints) == 1 and endpoints[0]["URL"] == "unix:///var/run/docker.sock",
            "Expected one dedicated Base TEST Docker endpoint")
    endpoint = endpoints[0]["Id"]
    verify_registry_manifest(api, endpoint, admin, image)
    stacks = api.call("/stacks", token=admin)
    require(len(stacks) <= 1 and all(item["Name"] == stack_name and item["EndpointId"] == endpoint
                                    for item in stacks), "Unexpected workload on the dedicated Base TEST endpoint")
    users = api.call("/users", token=admin)
    require(all(item["Username"] in ("admin", release_user) for item in users),
            "Unexpected account on the dedicated Base TEST Portainer")
    existing = [item for item in users if item["Username"] == release_user]
    policies = endpoints[0].get("UserAccessPolicies") or {}
    account_ids = {str(user["Id"]) for user in existing}
    require(not (endpoints[0].get("TeamAccessPolicies") or {}) and set(policies) <= account_ids,
            "Unexpected access policy on the dedicated Base TEST endpoint")
    if not existing:
        require(not stacks, "An existing Base TEST stack needs its original scoped account")
        created = api.call("/users", method="POST", token=admin,
                           data={"Username": release_user, "Password": value["release_password"], "Role": 2})
        existing = [created]
    require(len(existing) == 1 and existing[0]["Role"] == 2, "Unexpected Base TEST release account role")
    user_id = str(existing[0]["Id"])
    if not policies:
        api.call(f"/endpoints/{endpoint}", method="PUT", token=admin,
                 data={"UserAccessPolicies": {user_id: {"RoleId": 0}}})
    release = api.login(release_user, value["release_password"])
    visible = api.call("/endpoints", token=release)
    require([item["Id"] for item in visible] == [endpoint], "Release account escaped the Base TEST endpoint")
    listed = api.call("/stacks", token=release)
    require(len(listed) == len(stacks) and all(item["Name"] == stack_name and item["EndpointId"] == endpoint
                                             for item in listed), "Unexpected Base TEST stack visibility")
    return {f"{product}_test_backend": "verified", "registry_manifest": "verified",
            "stack": "visible" if listed else "pending_release",
            "endpoint_id": endpoint, "stack_name": stack_name,
            "stack_id": listed[0]["Id"] if listed else None}


if __name__ == "__main__":
    try:
        value = inputs()
        product = product_name()
        if sys.argv[1:] == ["prepare"]:
            stage(value, product)
        elif sys.argv[1:] == ["provision"]:
            image = json.loads(Path("/opt/craft/release.json").read_text())["image"]
            print(json.dumps(provision(Api(value["server_ca"], product), value, image, product)))
        else:
            raise SetupError("Unsupported Base TEST bootstrap stage")
    except SetupError as error:
        raise SystemExit(str(error)) from None
    except (OSError, ValueError, TypeError, KeyError, URLError):
        raise SystemExit("Private Base TEST bootstrap could not verify its inputs or endpoint") from None
