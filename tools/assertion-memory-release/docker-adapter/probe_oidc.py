"""Protected job client for one read-only Base TEST OIDC check."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from probe_transport import PORT, direct_base_address, dispatch_environment, matched_base_host_pin
import socket

COMMAND = "configured-base-test-oidc"
DESCRIPTOR = b'{"environment":"test","image":"ghcr.io/bonzar/assertion-memory@sha256:601045141e0384b4fdad66e6f911c413cfee94f4f6e7d43a77016dd7059e605b","release_id":471473455,"service":"base","source":"6c5ec13193b4f9c0c514e359c7ff18268af42899","tag":"assertion-memory-v9.1.32"}'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def identity_token(env):
    endpoint = urlsplit(env["ACTIONS_ID_TOKEN_REQUEST_URL"])
    if (endpoint.scheme != "https" or not endpoint.hostname
            or not endpoint.hostname.endswith(".actions.githubusercontent.com")
            or endpoint.username or endpoint.password or endpoint.port not in (None, 443)
            or endpoint.fragment):
        raise ValueError("unexpected_identity_endpoint")
    fields = parse_qsl(endpoint.query, keep_blank_values=True)
    if any(key == "audience" for key, _ in fields):
        raise ValueError("unexpected_identity_audience")
    binding = "craft:base:test:deployment:sha256:" + hashlib.sha256(DESCRIPTOR).hexdigest()
    url = urlunsplit(endpoint._replace(query=urlencode([*fields, ("audience", binding)])))
    request = Request(url, headers={"Authorization": "Bearer " + env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
    with build_opener(NoRedirect()).open(request, timeout=8) as response:
        token = json.loads(response.read(20000))["value"]
    if not isinstance(token, str) or not 0 < len(token) <= 16384:
        raise ValueError("invalid_identity_response")
    return token


def probe(env, run=subprocess.run, get_token=identity_token):
    env = dispatch_environment(env)
    host = direct_base_address(env["CANDIDATE_HOST"], socket.getaddrinfo)
    pin = matched_base_host_pin(env["CANDIDATE_HOST_PIN"].strip())
    with TemporaryDirectory(prefix="base-oidc-") as directory:
        identity = Path(directory) / "key"
        known = Path(directory) / "known_hosts"
        for path, value in ((identity, env["CANDIDATE_KEY"].strip() + "\n"),
                            (known, f"[{host}]:{PORT} {pin}\n")):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as output:
                output.write(value)
        args = ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-p", str(PORT),
                "-i", str(identity), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlgorithms=ssh-ed25519",
                "-o", "ClearAllForwardings=yes", "-o", "ControlPath=none",
                "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={known}",
                "-o", "ConnectTimeout=10", f"assertion-cfg-base-test-deploy@{host}", COMMAND]
        payload = json.dumps({"descriptor": base64.b64encode(DESCRIPTOR).decode("ascii"),
                              "identity": get_token(env)}).encode("ascii")
        result = run(args, input=payload, capture_output=True, timeout=35,
                     env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
    return result.returncode == 0 and result.stdout == b"base_test_oidc_verified\n"


if __name__ == "__main__":
    try:
        accepted = probe(os.environ)
    except Exception:
        accepted = False
    print("base_test_oidc_verified" if accepted else "base_test_oidc_failed")
    raise SystemExit(0 if accepted else 1)
