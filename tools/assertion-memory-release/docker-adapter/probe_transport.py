"""Probe only the commissioned deny-only TEST SSH gate. Sends no archive."""
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory


PORT = 22222
TAILNET = ipaddress.ip_network("100.64.0.0/10")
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


def probe(profile, env, run=subprocess.run, connect=socket.create_connection):
    direct = profile == "visual-direct"
    account, admitted, denied = TARGETS["visual" if direct else profile]
    for name, category in (("CANDIDATE_HOST", "candidate_host_missing"),
                           ("CANDIDATE_HOST_PIN", "candidate_pin_missing"),
                           ("CANDIDATE_KEY", "candidate_key_missing")):
        if not env.get(name, "").strip():
            raise ProbeFailure(category)
    host = env["CANDIDATE_HOST"]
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
    if pin.startswith(host_field + " "):
        pin = pin[len(host_field) + 1:]
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]{60,120}", pin):
        raise ProbeFailure("candidate_pin_invalid")
    key = env["CANDIDATE_KEY"].strip()
    if not (key.startswith("-----BEGIN OPENSSH PRIVATE KEY-----\n")
            and key.endswith("\n-----END OPENSSH PRIVATE KEY-----")):
        raise ProbeFailure("candidate_key_envelope_invalid")
    verify_tcp(host, connect)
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
            if direct:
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
            for command, error in ((admitted, "test_receiver_not_commissioned"),
                                   (denied, "command_denied")):
                result = run([*args, command], input=b"", capture_output=True, timeout=15,
                             env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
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
    finally:
        os.umask(old)


if __name__ == "__main__":
    try:
        profile, = sys.argv[1:]
        probe(profile, os.environ)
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
