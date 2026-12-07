"""Probe only the commissioned deny-only TEST SSH gate. Sends no archive."""
import base64
import binascii
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep


PORT = 22222
TAILNET = ipaddress.ip_network("100.64.0.0/10")
BASE_TEST_HOST_FINGERPRINT = "HazVqFSOHnaJmzl4H1z9qP2yhjrx/fi7wCtrMbksj3I"
TARGETS = {
    "base": ("assertion-cfg-base-test-deploy", "configured-base-test",
             "configured-prod-receive"),
    "visual": ("assertion-cfg-vis-test-deploy", f"deploy-visual test {'0' * 40} {'0' * 64}",
               f"deploy-visual prod {'0' * 40} {'0' * 64}"),
}


class ProbeFailure(ValueError):
    """Safe diagnostic category that contains no runner output or input."""


def ssh_failure(stderr):
    diagnostic = stderr.lower()
    for needle, category in (
        (b"host key verification failed", "ssh_host_pin_rejected"),
        (b"remote host identification has changed", "ssh_host_pin_rejected"),
        (b"permission denied", "ssh_identity_rejected"),
        (b"error in libcrypto", "ssh_key_parse_failed"),
        (b"invalid format", "ssh_key_parse_failed"),
        (b"connection timed out", "ssh_connect_timeout"),
        (b"connection refused", "ssh_connect_refused"),
        (b"no route to host", "ssh_no_route"),
    ):
        if needle in diagnostic:
            return category
    return "ssh_gate_unreachable"


def last_ssh_stage(stderr):
    # OpenSSH diagnostics stay in memory. Only fixed stage labels reach Actions.
    lines = (stderr or b"").splitlines()
    for marker, stage in (
        (b"debug1: Sending command:", "command_sent"),
        (b"Authenticated to ", "authenticated"),
        (b"Authenticated using ", "auth_in_progress"),
        (b"debug1: Authentication succeeded", "authenticated"),
        (b"debug1: Server accepts key:", "auth_in_progress"),
        (b"debug1: Offering public key:", "auth_in_progress"),
        (b"debug1: Authentications that can continue:", "auth_in_progress"),
        (b"debug1: SSH2_MSG_SERVICE_ACCEPT received", "auth_in_progress"),
        (b"debug1: Host ", "host_key_verified"),
        (b"debug1: Remote protocol version ", "banner_received"),
        (b"debug1: Connection established.", "tcp_connected"),
        (b"debug1: Connecting to ", "tcp_connecting"),
    ):
        if any(line.startswith(marker) and
               (stage != "host_key_verified" or line.endswith(b"is known and matches the ED25519 host key."))
               for line in lines):
            return stage
    return "unconfirmed"


def run_admitted_probe(run, args, *, pause=sleep):
    for attempt in range(1, 4):
        result = run(args, input=b"", capture_output=True, timeout=15,
                     env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        if (attempt == 3 or result.returncode != 255
                or ssh_failure(result.stderr) != "ssh_connect_timeout"
                or last_ssh_stage(result.stderr) not in (
                    "tcp_connecting", "tcp_connected", "banner_received", "host_key_verified",
                )):
            return result
        print(f"TEST direct SSH pre-auth connection timed out (attempt {attempt}/3); retrying",
              flush=True)
        pause(attempt)


def verify_tcp(host, connect):
    try:
        with connect((host, PORT), timeout=5):
            pass
    except TimeoutError:
        raise ProbeFailure("tailnet_tcp_timeout") from None
    except ConnectionRefusedError:
        raise ProbeFailure("tailnet_tcp_refused") from None
    except OSError:
        raise ProbeFailure("tailnet_tcp_unavailable") from None


def direct_base_address(host, resolve):
    try:
        addresses = {ipaddress.IPv4Address(host)}
    except ValueError:
        if (re.fullmatch(r"[0-9.]+", host) or len(host) > 253 or not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", p)
                                        for p in host.split(".")) or "." not in host):
            raise ProbeFailure("candidate_host_invalid") from None
        try:
            addresses = {ipaddress.IPv4Address(item[4][0]) for item in
                         resolve(host, PORT, socket.AF_INET, socket.SOCK_STREAM)}
        except OSError:
            raise ProbeFailure("candidate_dns_unavailable") from None
    if len(addresses) != 1 or not all(address.is_global for address in addresses):
        raise ProbeFailure("candidate_host_not_single_public_ipv4")
    return str(next(iter(addresses)))


def matched_base_host_pin(pin):
    previous = re.fullmatch(r"\[([0-9.]+)\]:22222 (ssh-ed25519 [A-Za-z0-9+/=]{60,120})", pin)
    if previous:
        try:
            previous_host = ipaddress.IPv4Address(previous[1])
        except ValueError:
            raise ProbeFailure("candidate_pin_invalid") from None
        if previous_host not in TAILNET:
            raise ProbeFailure("candidate_pin_invalid")
        pin = previous[2]
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]{60,120}", pin):
        raise ProbeFailure("candidate_pin_invalid")
    try:
        wire = base64.b64decode(pin.split()[1], validate=True)
    except binascii.Error:
        raise ProbeFailure("candidate_pin_invalid") from None
    fingerprint = base64.b64encode(hashlib.sha256(wire).digest()).decode().rstrip("=")
    if fingerprint != BASE_TEST_HOST_FINGERPRINT:
        raise ProbeFailure("candidate_pin_not_match_a")
    return pin


def probe(profile, env, run=subprocess.run, connect=socket.create_connection, resolve=socket.getaddrinfo):
    direct = profile in ("visual-direct", "base-direct")
    account, admitted, denied = TARGETS[profile.removesuffix("-direct")]
    for name, category in (("CANDIDATE_HOST", "candidate_host_missing"),
                           ("CANDIDATE_HOST_PIN", "candidate_pin_missing"),
                           ("CANDIDATE_KEY", "candidate_key_missing")):
        if not env.get(name, "").strip():
            raise ProbeFailure(category)
    host = env["CANDIDATE_HOST"]
    if profile == "base-direct":
        host = direct_base_address(host, resolve)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ProbeFailure("candidate_host_invalid") from None
    if direct and (address.version != 4 or not address.is_global):
        raise ProbeFailure("candidate_host_not_public_ipv4")
    if not direct and address not in TAILNET:
        raise ProbeFailure("candidate_host_not_private")
    host_field = f"[{host}]:{PORT}"
    pin = env["CANDIDATE_HOST_PIN"].strip()
    if profile == "base-direct":
        pin = matched_base_host_pin(pin)
    if pin.startswith(host_field + " "):
        pin = pin[len(host_field) + 1:]
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]{60,120}", pin):
        raise ProbeFailure("candidate_pin_invalid")
    key = env["CANDIDATE_KEY"].strip()
    if not (key.startswith("-----BEGIN OPENSSH PRIVATE KEY-----\n")
            and key.endswith("\n-----END OPENSSH PRIVATE KEY-----")):
        raise ProbeFailure("candidate_key_envelope_invalid")
    started = monotonic()
    verify_tcp(host, connect)
    if profile == "base-direct":
        print(f"TEST direct TCP precheck: passed ({monotonic() - started:.3f}s)", flush=True)
    old = os.umask(0o077)
    try:
        with TemporaryDirectory(prefix="test-wif-ssh-") as folder:
            identity = Path(folder) / "key"
            known_hosts = Path(folder) / "known_hosts"
            identity.write_text(key + "\n", encoding="ascii")
            known_hosts.write_text(f"{host_field} {pin}\n", encoding="ascii")
            args = ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-p", str(PORT),
                    "-i", str(identity), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                    "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlgorithms=ssh-ed25519",
                    "-o", "ClearAllForwardings=yes", "-o", "GlobalKnownHostsFile=/dev/null",
                    "-o", f"UserKnownHostsFile={known_hosts}", "-o", "ConnectTimeout=10",
                    f"{account}@{host}"]
            if profile == "base-direct":
                args[1:1] = ["-v", "-S", str(Path(folder) / "control")]
            if profile == "visual-direct":
                for command, expected, code in (
                    ("receiver-preflight", f"receiver-preflight TEST {account}", 0),
                    ("invalid-command", "command_denied", 1),
                ):
                    result = run([*args, command], input=b"", capture_output=True, timeout=15,
                                 env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
                    if result.returncode == 255:
                        raise ProbeFailure(ssh_failure(result.stderr))
                    if result.returncode != code or result.stdout.strip() != expected.encode("ascii"):
                        raise ProbeFailure("unexpected_gate_reply")
                return
            try:
                for stage, command, error in (
                    ("admitted_readback", admitted, "test_receiver_not_commissioned"),
                    ("denied_command", denied, "command_denied"),
                ):
                    session_args = args
                    if profile == "base-direct":
                        options = (["-o", "ControlMaster=auto", "-o", "ControlPersist=20s"]
                                   if stage == "admitted_readback"
                                   else ["-o", "ProxyCommand=/usr/bin/false"])
                        session_args = [*args[:-1], *options, args[-1]]
                    started = monotonic()
                    try:
                        if profile == "base-direct" and stage == "admitted_readback":
                            result = run_admitted_probe(run, [*session_args, command])
                        else:
                            result = run([*session_args, command], input=b"", capture_output=True, timeout=15,
                                         env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
                    except subprocess.TimeoutExpired as failure:
                        if profile != "base-direct":
                            raise
                        raise ProbeFailure(
                            f"ssh_{stage}_timeout after {last_ssh_stage(failure.stderr)} "
                            f"({monotonic() - started:.3f}s)"
                        ) from None
                    if result.returncode == 255:
                        raise ProbeFailure(ssh_failure(result.stderr))
                    if result.returncode != 1 or len(result.stdout) > 256:
                        raise ProbeFailure("unexpected_ssh_status")
                    try:
                        response = json.loads(result.stdout)
                    except (UnicodeError, ValueError):
                        raise ProbeFailure("unexpected_gate_reply") from None
                    if response != {"status": "rejected", "error": error}:
                        raise ProbeFailure("unexpected_gate_reply")
                    if profile == "base-direct":
                        print(f"TEST direct SSH {stage}: passed ({monotonic() - started:.3f}s)", flush=True)
            finally:
                if profile == "base-direct":
                    try:
                        run([*args[:-1], "-O", "exit", args[-1]], input=b"",
                            capture_output=True, timeout=3,
                            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
                    except subprocess.TimeoutExpired:
                        pass  # ControlPersist bounds the remaining idle lifetime.
    finally:
        os.umask(old)


def dispatch_environment(env):
    # Read the one-time dispatch value without echoing it in the job's env
    # header. The regular protected environment variable remains the default.
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    inputs = event.get("inputs") or {}
    require_host = inputs.get("direct_host", "")
    if not isinstance(require_host, str):
        raise ProbeFailure("candidate_host_invalid")
    return {**env, "CANDIDATE_HOST": require_host} if require_host else env


if __name__ == "__main__":
    try:
        profile, = sys.argv[1:]
        env = dispatch_environment(os.environ) if profile == "base-direct" else os.environ
        probe(profile, env)
    except ProbeFailure as failure:
        print(f"TEST transport probe failed: {failure}; no archive was sent", file=sys.stderr)
        raise SystemExit(1)
    except subprocess.TimeoutExpired:
        print("TEST transport probe failed: ssh_process_timeout; no archive was sent", file=sys.stderr)
        raise SystemExit(1)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        print("TEST transport probe failed; no archive was sent", file=sys.stderr)
        raise SystemExit(1)
    print("TEST strict host pin, scoped SSH key and deny-only forced command: PASS")
