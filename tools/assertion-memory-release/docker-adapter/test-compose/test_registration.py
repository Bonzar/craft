"""The TEST target can be re-registered without changing any other controls."""
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import stage_test


class GitHub:
    def __init__(self):
        self.values = {}
        self.calls = Counter()

    def __call__(self, method, path, token, data=None, missing=False):
        if path == "/app/installations/1/access_tokens":
            assert data == {"repositories": ["craft"], "permissions": {"environments": "write"}}
            return {"token": "installation", "permissions": {"environments": "write"}}
        if path == "/installation/repositories":
            return {"repositories": [{"full_name": stage_test.REPO}], "total_count": 1}
        if path == "/installation/token":
            assert method == "DELETE"
            return {}
        scope = next(e for e in stage_test.TEST if f"/environments/{e}/" in path)
        assert path.startswith(f"/repos/{stage_test.REPO}/environments/{scope}/")
        if path.endswith("/secrets/public-key"):
            return {"key_id": "fixture", "key": "fixture"}
        self.calls[method, path] += 1
        if method == "GET":
            return self.values.get(path)
        if method == "POST":
            self.values[f"{path}/{data['name']}"] = data
        elif method in ("PUT", "PATCH"):
            self.values[path] = data
        else:
            raise AssertionError(method)
        return {}


def candidates(host):
    return {scope: ({"vm_id": "test-vm", "ssh_host": host, "ssh_port": "22222",
                     "ssh_key": f"test-key-{scope}"}, "test-pin", b"test-public")
            for scope in stage_test.TEST}


def test_registration():
    request = GitHub()
    app = {"installation_id": "1"}
    old, new = candidates("198.51.100.1"), candidates("198.51.100.2")
    with redirect_stdout(StringIO()), patch.object(stage_test, "app_jwt", return_value="jwt"), \
            patch.object(stage_test, "seal", return_value="encrypted"):
        stage_test.stage(app, old, request, mode="register-test-target")
        stage_test.stage(app, new, request)
        for scope in stage_test.TEST:
            base = f"/repos/{stage_test.REPO}/environments/{scope}/variables/"
            assert request.values[base + "RELEASE_SSH_HOST"]["value"] == "198.51.100.1"
            assert request.values[base + "RELEASE_DIRECT_TEST_SSH_HOST"]["value"] == "198.51.100.2"
        stage_test.stage(app, new, request, mode="register-test-target")
        stage_test.stage(app, new, request, mode="register-test-target")
        for scope in stage_test.TEST:
            base = f"/repos/{stage_test.REPO}/environments/{scope}/variables/"
            path = base + "RELEASE_SSH_HOST"
            assert request.values[path]["value"] == "198.51.100.2"
            assert request.calls["PATCH", path] == 1
        assert all("RELEASE_ENABLE" not in path and "prod" not in path for path in request.values)


if __name__ == "__main__":
    test_registration()
    print("TEST-only old → new target and idempotent readback: PASS")
