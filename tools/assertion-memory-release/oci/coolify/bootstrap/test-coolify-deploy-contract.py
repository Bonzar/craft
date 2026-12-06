"""Offline review of the proposed Coolify request boundary."""
import json
import re
import unittest

SERVICE = "/api/v1/services/synthetictestservice0001"
IMAGES = {
    "BASE_IMAGE": "ghcr.io/example/fixture-base",
    "VISUAL_IMAGE": "ghcr.io/example/fixture-visual",
}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def upstream_request(method, target, content_type, body):
    if (method, target) == ("POST", SERVICE + "/restart") and not body:
        return "POST", SERVICE + "/restart?latest=true", b""
    if (method, target) != ("PATCH", SERVICE + "/envs"):
        raise ValueError("operation outside the allowlist")
    if content_type != "application/json" or not 1 <= len(body) <= 512:
        raise ValueError("unexpected body")
    payload = json.loads(body.decode("utf-8"), object_pairs_hook=unique_object)
    if not isinstance(payload, dict) or payload.keys() != {"key", "value"}:
        raise ValueError("unexpected JSON shape")
    key, value = payload["key"], payload["value"]
    if not isinstance(key, str) or key not in IMAGES or not isinstance(value, str):
        raise ValueError("unexpected variable")
    if not re.fullmatch(re.escape(IMAGES[key]) + r"@sha256:[0-9a-f]{64}", value):
        raise ValueError("unexpected image reference")
    canonical_body = json.dumps({"key": key, "value": value}).encode()
    return "PATCH", SERVICE + "/envs", canonical_body


class DeployContractTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.value = IMAGES["BASE_IMAGE"] + "@sha256:" + "a" * 64
        self.body = json.dumps({"key": "BASE_IMAGE", "value": self.value}).encode()

    def submit(self, method, target, body, content_type="application/json"):
        self.calls.append(upstream_request(method, target, content_type, body))

    def test_only_two_fixed_variables_and_restart(self):
        for key, image in IMAGES.items():
            body = {"key": key, "value": image + "@sha256:" + "b" * 64}
            self.submit("PATCH", SERVICE + "/envs", json.dumps(body).encode())
            self.assertEqual(json.loads(self.calls[-1][2]), body)
        self.submit("POST", SERVICE + "/restart", b"")
        self.assertEqual(self.calls[-1], ("POST", SERVICE + "/restart?latest=true", b""))

    def test_rejected_inputs_never_reach_upstream(self):
        patch = SERVICE + "/envs"
        restart = SERVICE + "/restart"
        patch_cases = [
            self.body.replace(b"BASE_IMAGE", b"OTHER_ENV"),
            self.body.replace(b"BASE_IMAGE", b"VISUAL_IMAGE"),
            self.body.replace(b"fixture-base", b"other-image"),
            self.body.replace(b"@sha256:" + b"a" * 64, b":latest"),
            self.body.replace(b"@sha256:" + b"a" * 64, b"@sha256:aa"),
            self.body[:-1] + b', "comment":"extra"}',
            self.body[:-1] + b', "key":"BASE_IMAGE"}',
            self.body[:-1] + b', "value":"duplicate"}',
            self.body + b"{}",
            self.body + b" " * 512,
            b"[]",
        ]
        cases = [("PATCH", patch, body, "application/json") for body in patch_cases]
        cases += [
            ("PATCH", patch, self.body, "text/plain"),
            ("PATCH", patch + "/synthetic-env-uuid", self.body, "application/json"),
            ("PATCH", patch + "?is_literal=true", self.body, "application/json"),
            ("PATCH", patch.replace("0001", "0002"), self.body, "application/json"),
            ("GET", restart, b"", "application/json"),
            ("POST", restart.replace("0001", "0002"), b"", "application/json"),
            ("POST", restart + "?latest=false", b"", "application/json"),
            ("POST", restart, b'{"latest":false}', "application/json"),
            ("POST", "/api/v1/deploy?tag=all", b"", "application/json"),
        ]
        for method, target, body, content_type in cases:
            with self.subTest(method=method, target=target, body=body[:120]):
                with self.assertRaises(ValueError):
                    self.submit(method, target, body, content_type)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
