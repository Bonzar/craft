"""Probe only the commissioned deny-only TEST SSH gate. Sends no archive."""
import ipaddress
import json
import os
from pathlib import Path
import re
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


def probe(profile, env, run=subprocess.run):
    account, admitted, denied = TARGETS[profile]
    host = env["CANDIDATE_HOST"]
    if ipaddress.ip_address(host) not in TAILNET:
        raise ValueError("candidate must be in the private tailnet")
    host_field = f"[{host}]:{PORT}"
    pin = env["CANDIDATE_HOST_PIN"].strip()
    if pin.startswith(host_field + " "):
        pin = pin[len(host_field) + 1:]
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]{60,120}", pin):
        raise ValueError("invalid candidate host pin")
    key = env["CANDIDATE_KEY"].strip()
    if not (key.startswith("-----BEGIN OPENSSH PRIVATE KEY-----\n")
            and key.endswith("\n-----END OPENSSH PRIVATE KEY-----")):
        raise ValueError("invalid candidate key")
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
            for command, error in ((admitted, "test_receiver_not_commissioned"),
                                   (denied, "command_denied")):
                result = run([*args, command], input=b"", capture_output=True, timeout=15,
                             env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
                if result.returncode != 1 or len(result.stdout) > 256:
                    raise ValueError("SSH did not reach the expected fail-closed gate")
                if json.loads(result.stdout) != {"status": "rejected", "error": error}:
                    raise ValueError("unexpected TEST gate reply")
    finally:
        os.umask(old)


if __name__ == "__main__":
    try:
        profile, = sys.argv[1:]
        probe(profile, os.environ)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        print("TEST transport probe failed; no archive was sent", file=sys.stderr)
        raise SystemExit(1)
    print("TEST WIF, strict host pin, scoped SSH key and deny-only forced command: PASS")
