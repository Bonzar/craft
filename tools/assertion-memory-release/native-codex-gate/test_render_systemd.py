from pathlib import PurePosixPath
import argparse
import unittest
from render_systemd import path, render

class RenderSystemd(unittest.TestCase):
    def setUp(self):
        self.front = path("/var/lib/craft-test/runtime-test/base/codex/app-server.sock")
        self.native = path("/run/craft-codex-service/client/app-server.sock")
        self.workdir = path("/var/lib/craft-codex-base-test-empty")

    def test_native_and_private(self):
        out = render(self.front, self.native, self.workdir, 1002, 1003)
        s = out["craft-codex-base-test.socket"]
        u = out["craft-codex-base-test.service"]
        self.assertIn(f"ExecStartPost=/usr/bin/chown --no-dereference 10000:10000 {self.front}", s)
        self.assertNotIn("SocketUser=", s)
        self.assertIn("SocketMode=0600", s)
        self.assertIn("RestrictAddressFamilies=AF_UNIX", u)
        self.assertIn("ProtectHome=yes", u)
        self.assertIn("--socket-activation", u)
        self.assertIn("/tmp/codex-daemon-1002/5e3fba4f6c858f9f200336f61b2070f18789575c67f1a8af53312642cbbddd56", u)
        self.assertNotIn("Requires=craft-codex.service", u)

    def test_explicit_prod_is_disjoint_and_still_private(self):
        prod_front = path("/var/lib/craft-platform/runtime-prod/base/codex/app-server.sock")
        prod_workdir = path("/var/lib/craft-codex-base-prod-empty")
        default = render(self.front, self.native, self.workdir, 1002, 1003)
        self.assertEqual(default, render(self.front, self.native, self.workdir, 1002, 1003, stage="test"))
        units = render(prod_front, self.native, prod_workdir, 1002, 1003, stage="prod")
        self.assertEqual(set(units), {"craft-codex-base-prod.socket", "craft-codex-base-prod.service"})
        self.assertFalse(set(units) & set(default))
        sock = units["craft-codex-base-prod.socket"]
        proc = units["craft-codex-base-prod.service"]
        self.assertIn(f"ListenStream={prod_front}", sock)
        self.assertIn(f"ExecStartPost=/usr/bin/chown --no-dereference 10000:10000 {prod_front}", sock)
        self.assertIn("SocketMode=0600", sock)
        self.assertIn(f"--workdir {prod_workdir}", proc)
        self.assertIn("RestrictAddressFamilies=AF_UNIX", proc)
        self.assertNotIn("runtime-test", sock + proc)
        self.assertNotIn("craft-codex-base-test", sock + proc)
        for front, workdir, stage in (
            (self.front, prod_workdir, "prod"), (prod_front, self.workdir, "prod"),
            (prod_front, prod_workdir, "test"), (prod_front, prod_workdir, "../../prod"),
        ):
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                render(front, self.native, workdir, 1002, 1003, stage=stage)

    def test_refuses_wrong_scopes(self):
        for front, native, cwd, uid, gid in (
            (PurePosixPath("/run/craft-codex-service/bridge"), self.native, self.workdir, 1002, 1003),
            (self.front, PurePosixPath("/run/craft-codex-service/bridge"), self.workdir, 1002, 1003),
            (self.front, self.native, PurePosixPath("/home"), 1002, 1003),
            (self.front, self.native, self.workdir, 0, 1003),
            (self.front, self.native, self.workdir, 10000, 1003),
        ):
            with self.subTest(front=front, native=native, cwd=cwd, uid=uid):
                with self.assertRaises(ValueError):
                    render(front, native, cwd, uid, gid)
        for invalid in ("/tmp/../etc", "/run/has space", "/run/%n", "./test", "/run/test\n"):
            with self.assertRaises(argparse.ArgumentTypeError):
                path(invalid)

if __name__ == "__main__":
    unittest.main()
