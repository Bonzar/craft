"""Exercise Manager's VPC reply path and native sockets in a disposable container.

Run as root with --privileged --network none and no published ports. The Gateway
peers, Manager bridge and VLESS sink exist only in this container's namespaces.
"""
import argparse
import concurrent.futures
import contextlib
import http.server
import json
import os
from pathlib import Path
import runpy
import subprocess
import threading

EGRESS = Path("/usr/local/lib/craft-manager/gitops/manager_egress.py")
LEGACY_POLICY = Path("/usr/local/share/craft-manager/bootstrap/manager/vpc-return-policy.py")
PYTHON = "/opt/craft-manager-gate/bin/python"
API_NS = "fixture-api-gateway"
NATIVE_NS = "fixture-native"
GATEWAY = "192.168.80.1"
MANAGER = "192.168.80.2"
RETURN_SCOPE = "198.19.0.0/16"
TUNNEL_CONTROL = "203.0.113.4"
PEERS = {"TEST": ("198.19.35.143", 8443), "PROD": ("198.19.35.132", 8444)}
HTTP = {"/visual": 200, "/api/v1/health": 200, "/api/v1/graph": 401}


def command(*args, timeout=8):
    return subprocess.check_output(args, text=True, timeout=timeout)


def ip(*args):
    return command("ip", "-4", *args)


def api_namespace(*args):
    return command("ip", "-n", API_NS, *args)


def route(destination):
    return json.loads(ip("-j", "route", "get", destination))[0]


def return_route():
    return json.loads(ip("-j", "route", "show", "exact", RETURN_SCOPE))


def tunnel_default():
    ip("route", "replace", "default", "dev", "craftvless")


def simulate_topology():
    command("ip", "link", "add", "eth0", "type", "veth", "peer", "name", "gateway-port")
    command("ip", "link", "set", "gateway-port", "netns", API_NS)
    command("ip", "link", "add", "craftvless", "type", "veth", "peer", "name", "fixture-sink")
    for link in ("eth0", "craftvless", "fixture-sink", "lo"):
        command("ip", "link", "set", link, "up")
    ip("addr", "add", MANAGER + "/24", "dev", "eth0")
    api_namespace("link", "set", "lo", "up")
    api_namespace("link", "set", "gateway-port", "up")
    api_namespace("addr", "add", GATEWAY + "/24", "dev", "gateway-port")
    for peer, _ in PEERS.values():
        api_namespace("addr", "add", peer + "/32", "dev", "lo")
    # Only namespace-local policy; never let reverse-path filtering hide a
    # missing reply route in this isolated simulation.
    for scope in ("all", "default", "eth0"):
        Path(f"/proc/sys/net/ipv4/conf/{scope}/rp_filter").write_text("0\n")
    tunnel_default()


class FixtureIngress(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(HTTP.get(self.path, 404))
        self.end_headers()

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def ingress_servers():
    servers = [http.server.ThreadingHTTPServer(("0.0.0.0", port), FixtureIngress)
               for _, port in PEERS.values()]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


def curl(url, peer=None):
    scope = ["ip", "netns", "exec", API_NS] if peer else []
    source = ["--interface", peer] if peer else []
    result = subprocess.run([*scope, "curl", "--noproxy", "*", "--silent", *source,
                             "--max-time", "1.6", "--output", "/dev/null",
                             "--write-out", "%{http_code}", url],
                            text=True, capture_output=True, timeout=5)
    return result.returncode, result.stdout


def assert_unreachable(label):
    for stage, (peer, port) in PEERS.items():
        assert route(peer)["dev"] == "craftvless", stage
        assert curl(f"http://{MANAGER}:{port}/visual", peer) == (28, "000"), stage
        assert curl(f"http://127.0.0.1:{port}/visual") == (0, "200"), stage
    print(f"{label}: both gateway peers timed out while loopback returned 200", flush=True)


def assert_ready(label):
    installed = return_route()
    assert len(installed) == 1 and (installed[0]["dev"], installed[0]["gateway"]) == ("eth0", GATEWAY)
    assert route(TUNNEL_CONTROL)["dev"] == "craftvless"
    with concurrent.futures.ThreadPoolExecutor() as pool:
        checks = []
        for stage, (peer, port) in PEERS.items():
            assert route(peer)["dev"] == "eth0", stage
            for path, status in HTTP.items():
                checks.append((stage, path, status, pool.submit(curl, f"http://{MANAGER}:{port}{path}", peer)))
        for stage, path, status, future in checks:
            result = future.result()
            assert result == (0, str(status)), (stage, path, result)
    print(f"{label}: TEST and PROD both 200/200/401; unrelated egress remains tunnel", flush=True)


def confined_legacy_ip(*argv):
    if len(argv) == 1 and isinstance(argv[0], (list, tuple)):
        argv = argv[0]
    return command("ip", *argv)


@contextlib.contextmanager
def native_worker_fixture(path):
    # The shipping fixture itself insists on a fresh lo-only namespace, runs a
    # fake UNIX provider, and exercises the installed workers without model calls.
    p = subprocess.Popen(["ip", "netns", "exec", NATIVE_NS, PYTHON, "-I", "-B", str(path),
                          "isolated-container"])
    try:
        yield p
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-fixture", required=True, type=Path)
    parser.add_argument("--legacy-policy", default=LEGACY_POLICY, type=Path)
    options = parser.parse_args()
    assert os.geteuid() == 0 and Path("/.dockerenv").is_file(), "requires a disposable Docker container"
    assert set(os.listdir("/sys/class/net")) == {"lo"}, "requires Docker --network none"
    assert not json.loads(ip("-j", "route", "show", "default")), "requires a fresh namespace without a default route"
    assert options.native_fixture.is_file() and options.legacy_policy.is_file()
    legacy = runpy.run_path(str(options.legacy_policy))["restore_legacy_route"]
    created = []
    try:
        for ns in (API_NS, NATIVE_NS):
            command("ip", "netns", "add", ns)
            created.append(ns)
        simulate_topology()
        policy = runpy.run_path(str(EGRESS))
        with ingress_servers():
            assert_unreachable("no declared reply route")
            ip("route", "replace", "default", "via", GATEWAY, "dev", "eth0")
            networks = policy["gateway_return_networks"]({"gateway_return_cidrs": [RETURN_SCOPE]})
            policy["pin_gateway_return"](networks, GATEWAY)
            tunnel_default()
            with native_worker_fixture(options.native_fixture) as worker:
                assert_ready("signed forward policy")
                # Older Manager versions do not understand the declared field:
                # simulate their fresh namespace without carrying over the route.
                ip("route", "del", RETURN_SCOPE, "via", GATEWAY, "dev", "eth0")
                assert_unreachable("legacy namespace recreated")
                assert not return_route()
                legacy(confined_legacy_ip, GATEWAY)
                assert_ready("exact historical rollback replay")
                installed = return_route()
                legacy(confined_legacy_ip, GATEWAY)
                assert return_route() == installed
                assert_ready("idempotent rollback replay")
                ip("route", "del", RETURN_SCOPE, "via", GATEWAY, "dev", "eth0")
                ip("route", "add", RETURN_SCOPE, "dev", "craftvless")
                conflict = return_route()
                try:
                    legacy(confined_legacy_ip, GATEWAY)
                except (ValueError, RuntimeError):
                    pass
                else:
                    raise AssertionError("legacy recovery accepted an unexpected pre-existing route")
                assert return_route() == conflict, "legacy recovery modified a conflicting route"
                assert route(TUNNEL_CONTROL)["dev"] == "craftvless"
                print("legacy conflict refused without changing the tunnel or overwriting the route", flush=True)
                assert worker.wait(timeout=30) == 0, "synthetic native gateway TEST and PROD checks failed"
    finally:
        for ns in reversed(created):
            command("ip", "netns", "del", ns)


if __name__ == "__main__":
    main()
