"""Classify the existing Base TEST Actions SSH identity using public fingerprints only."""
import hmac
import ipaddress
import os
from pathlib import Path
import re
import subprocess
import tempfile

# A: original host receiver. B: archived container receiver.
CANDIDATES = {
    "A": ("SHA256:/GNKYSduC2qS3PnPcosp2ETwICid76ZOfen8AdLIGCY",
          "SHA256:HazVqFSOHnaJmzl4H1z9qP2yhjrx/fi7wCtrMbksj3I"),
    "B": ("SHA256:K6baHNlMKkm1IdkQvm4V9yaXcj16p0LNGF8WUomOBas",
          "SHA256:aRhrNzD5qc0t4TELMujL+IvbY4JxM6xMBr7SRwVCPF4"),
}
TOOL = "/usr/bin/ssh-keygen"
PUBLIC = re.compile(r"ssh-ed25519 [A-Za-z0-9+/=]{60,120}")


def keygen(*args, input_text=None):
    return subprocess.run(
        [TOOL, *args], input=input_text, text=True, check=True, timeout=5,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    ).stdout


def public_fingerprint(key):
    if not PUBLIC.fullmatch(key):
        raise ValueError("Invalid Ed25519 public key")
    match = re.fullmatch(r"256 (SHA256:[A-Za-z0-9+/]{43}) .*\(ED25519\)",
                         keygen("-E", "sha256", "-lf", "-", input_text=key + "\n").strip())
    if not match:
        raise ValueError("Invalid Ed25519 fingerprint")
    return match[1]


def match_identity(env):
    host = ipaddress.IPv4Address(env["CANDIDATE_HOST"])
    if host not in ipaddress.IPv4Network("100.64.0.0/10"):
        return "NONE"
    pin = env["CANDIDATE_HOST_PIN"].strip().removeprefix(f"[{host}]:22222 ")
    host_fingerprint = public_fingerprint(pin)

    private = env["CANDIDATE_KEY"].strip()
    if not (private.startswith("-----BEGIN OPENSSH PRIVATE KEY-----\n")
            and private.endswith("\n-----END OPENSSH PRIVATE KEY-----")):
        return "NONE"
    with tempfile.TemporaryDirectory(prefix="base-test-identity-") as directory:
        path = Path(directory) / "identity"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(private + "\n")
        fields = keygen("-y", "-P", "", "-f", str(path)).split()
        identity = public_fingerprint(" ".join(fields[:2]))

    matches = [name for name, (expected_key, expected_host) in CANDIDATES.items()
               if hmac.compare_digest(identity, expected_key)
               and hmac.compare_digest(host_fingerprint, expected_host)]
    return f"MATCH {matches[0]}" if len(matches) == 1 else "NONE"


def main():
    try:
        outcome = match_identity(os.environ)
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        outcome = "NONE"
    print(outcome)
    return 1 if outcome == "NONE" else 0


if __name__ == "__main__":
    raise SystemExit(main())
