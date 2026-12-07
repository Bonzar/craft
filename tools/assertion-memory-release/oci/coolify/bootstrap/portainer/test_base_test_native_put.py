import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import base_test_native_put as native


class ReconciliationTest(unittest.TestCase):
    def test_applied_put_with_lost_reply(self):
        first = {
            "service": "base", "environment": "test", "tag": "assertion-memory-v9.1.32",
            "source": "a" * 40, "release_id": 1,
            "image": "ghcr.io/bonzar/assertion-memory@sha256:" + "b" * 64,
        }
        second = dict(first, tag="assertion-memory-v9.2.0", release_id=2,
                      image="ghcr.io/bonzar/assertion-memory@sha256:" + "c" * 64)
        template = 'services:\n  base:\n    image: "__BASE_TEST_IMAGE_DIGEST__"\n'
        config = {
            "caller": ("synthetic protected workflow",), "stack": 3, "endpoint": 1,
            "stack_name": "fixture-base-test", "env": [], "template": template,
            "hash": hashlib.sha256(template.encode()).hexdigest(),
        }
        writes, runtime = [], {}
        with TemporaryDirectory() as directory:
            def invoke(descriptor):
                def put(path, payload):
                    writes.append((path, payload))
                    runtime.update(descriptor, healthy=False, release_verified=False)
                    if len(writes) == 1:
                        raise TimeoutError("synthetic lost response")

                return native.apply(
                    "configured-base-test-deploy", json.dumps(descriptor).encode(),
                    config, lambda value: (value, config["caller"]),
                    lambda stack: (stack, 1, "fixture-base-test", "standalone-string", []),
                    lambda image: runtime.get("healthy") is True and runtime.get("image") == image,
                    lambda stack, value: native.reserve_pending(directory, stack, value), put,
                )

            def readback(stack, descriptor):
                return (stack == 3 and runtime.get("healthy") is True
                        and runtime.get("release_verified") is True
                        and all(runtime.get(k) == v for k, v in descriptor.items()))

            with self.assertRaises(TimeoutError):
                invoke(first)
            self.assertFalse(native.reconcile_pending(directory, 3, first, readback))
            self.assertTrue(Path(directory, "stack-3.pending").exists())
            with self.assertRaisesRegex(ValueError, "unresolved_or_duplicate"):
                invoke(second)
            runtime.update(healthy=True, release_verified=True)
            self.assertFalse(native.reconcile_pending(directory, 3, second, readback))
            self.assertTrue(native.reconcile_pending(directory, 3, first, readback))
            self.assertEqual(invoke(first), "already_healthy")
            self.assertEqual(len(writes), 1)
            self.assertEqual(invoke(second), "awaiting_independent_readback")
            self.assertEqual(len(writes), 2)
            self.assertEqual(writes[1][0], "/api/stacks/3?endpointId=1")


if __name__ == "__main__":
    unittest.main()
