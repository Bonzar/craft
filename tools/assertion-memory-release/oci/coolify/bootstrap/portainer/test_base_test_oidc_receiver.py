"""Network-disabled Docker harness for the exact read-only receiver."""
import base64
import json
from pathlib import Path
import subprocess
import sys
import time
import types

sys.path[:0] = ["/bundle", "/bundle/install/deps"]
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
import base_test_oidc as oidc
import base_test_oidc_receiver as receiver

body = (Path("/bundle") / "descriptor.json").read_bytes().rstrip(b"\n")
descriptor = json.loads(body)
assert descriptor["tag"] == "assertion-memory-v9.1.32"
revision = "a" * 40
policy = {"descriptor": body.decode("ascii"), "revision": revision, "direct_job_claims": "absent"}
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
client = types.SimpleNamespace(get_signing_key_from_jwt=lambda _: types.SimpleNamespace(key=key.public_key()))
now = int(time.time())
claims = dict(iss=oidc.ISSUER, aud=oidc.audience(body), sub=oidc.SUBJECT, iat=now, nbf=now,
              exp=now + 120, jti="synthetic", repository=oidc.REPOSITORY,
              repository_id="1260097465", environment=oidc.ENVIRONMENT, ref="refs/heads/main",
              workflow_ref=oidc.WORKFLOW, workflow_sha=revision, sha=revision,
              runner_environment="github-hosted", run_attempt="1", event_name="workflow_dispatch")
seen = []


def check(data, payload):
    token = jwt.encode(data, key, algorithm="RS256")
    wire = json.dumps(dict(descriptor=base64.b64encode(payload).decode(), identity=token)).encode()
    receiver.verify_payload(wire, policy,
                            lambda t, b, **kw: oidc.verify_identity(t, b, key_client=client, **kw),
                            seen.append)


check(claims, body)
for modified, payload in ((claims, body + b" "), (claims | {"aud": "wrong"}, body),
                          (claims | {"job_workflow_ref": "reusable"}, body),
                          (claims | {"workflow_sha": "b" * 40}, body)):
    try:
        check(modified, payload)
    except ValueError:
        pass
    else:
        raise AssertionError("unexpected acceptance")
assert seen == [descriptor]
result = subprocess.run(["/bundle/install/gh", "--version"], capture_output=True, check=True)
assert result.stdout.startswith(b"gh version 2.106.1 ")
assert not Path("/var/run/docker.sock").exists()
print("clean receiver harness PASS: pinned gh, installed crypto wheels, signed fixture and bounded negatives")
