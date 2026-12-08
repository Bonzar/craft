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
