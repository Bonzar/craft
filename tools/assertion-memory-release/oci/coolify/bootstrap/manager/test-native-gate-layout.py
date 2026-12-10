import json
import os
from pathlib import Path
import runpy
import socket
import tempfile
import unittest
from unittest.mock import patch

layout = runpy.run_path(str(Path(__file__).with_name("native-gate-layout.py")))


class ManagerNativeLayoutTests(unittest.TestCase):
    def test_exact_upstream_derived_from_non_secret_existing_provider_coordinates(self):
        request = dict(uid=1001, gid=1002, rendezvous="/run/synthetic-provider/app-server.sock")
        uid, gid, parent, name = layout["physical"](request)
        self.assertEqual((uid, gid, str(parent)), (1001, 1002, "/tmp/codex-daemon-1001"))
        self.assertRegex(name, r"^[a-f0-9]{64}$")
        for change in ({"uid": 0}, {"uid": 10000}, {"gid": True},
                       {"rendezvous": "/tmp/../root/app-server.sock"},
                       {"rendezvous": "/home/user/app-server.sock"}, {"token": "no"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                layout["physical"]({**request, **change})

    def test_workdirs_are_distinct_and_cannot_be_taken_from_the_other_stage(self):
        with tempfile.TemporaryDirectory() as d:
            settings = Path(d) / "settings"
            def put(workpath, front="/run/craft-base-model/app-server.sock"):
                settings.write_text(json.dumps({"service": {"capture_app_server_workdir": workpath,
                                                           "capture_app_server_socket": front}}))
            for stage in ("test", "prod"):
                workpath = f"/var/lib/craft-codex-base-{stage}-empty"
                put(workpath)
                self.assertEqual(layout["workdir"](settings, stage, verify_on_host=False), workpath)
                with self.assertRaises(ValueError):
                    layout["workdir"](settings, "prod" if stage == "test" else "test", verify_on_host=False)
            put("/var/lib/craft-codex-base-prod-empty", "/run/native-provider/app-server.sock")
            with self.assertRaises(ValueError):
                layout["workdir"](settings, "prod", verify_on_host=False)

    def test_upstream_requires_private_real_socket_not_a_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            parent = Path(d).resolve() / "provider"
            parent.mkdir(mode=0o700)
            path = parent / "socket"
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(str(path))
                path.chmod(0o600)
                self.assertEqual(layout["endpoint"](parent, "socket", os.getuid()), path)
                alias = parent / "alias"
                alias.symlink_to(path)
                with self.assertRaises(ValueError):
                    layout["endpoint"](parent, "alias", os.getuid())
                path.chmod(0o666)
                with self.assertRaises(ValueError):
                    layout["endpoint"](parent, "socket", os.getuid())

    def test_only_explicit_lanes_may_enable_the_subsystem(self):
        self.assertEqual(layout["lanes"]({"test_lane": {}, "test": {}, "prod_lane": {}, "prod": {}}),
                         ("test", "prod"))
        for cfg in ({}, {"test_lane": {}}, {"prod_lane": {}, "test": {}}):
            with self.assertRaises(ValueError):
                layout["lanes"](cfg)

    def test_migration_checks_all_rendered_ingress_before_staging_any_front(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = root / "closed.json"
            cfg.write_text(json.dumps(dict(native_gate={}, test_lane={}, test={}, prod_lane={}, prod={})))
            sources = root / "rendered"
            sources.mkdir()
            for stage in ("test", "prod"):
                live = root / ("runtime-" + stage) / "ingress-tls"
                live.mkdir(parents=True)
                (live / "nginx.conf").write_text(stage)
                (sources / (stage + ".owner-https.conf")).write_text(stage)
            (sources / "prod.owner-https.conf").write_text("unexpected PROD change")
            prep = layout["prepare"]
            with patch.dict(prep.__globals__, {"host_inputs": unittest.mock.Mock()}) as ctx:
                with self.assertRaisesRegex(ValueError, "different browser ingress"):
                    prep(cfg, sources, True, ["test", "prod"])
                ctx["host_inputs"].assert_not_called()
                with self.assertRaises(ValueError):
                    prep(cfg, sources, True, ["test"])
                ctx["host_inputs"].assert_not_called()
                (sources / "prod.owner-https.conf").write_text("prod")
                prep(cfg, sources, True, ["test", "prod"])
                self.assertEqual([c.args[2] for c in ctx["host_inputs"].call_args_list], ["test", "prod"])
                self.assertEqual((root/"runtime-prod/ingress-tls/nginx.conf").read_text(), "prod")

    def test_selecting_manager_owned_front_does_not_touch_legacy_and_refuses_aliases(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            cfg = root / "closed.json"
            base = root / "runtime-test" / "base"
            legacy = base / "codex"
            legacy.mkdir(parents=True)
            native = base / "manager-codex"
            doc = dict(native_gate=dict(uid=1001, gid=1001, rendezvous="/run/demo/app-server.sock"),
                       test_lane={}, test={}, prod_lane={}, prod={})
            fn = layout["host_inputs"]
            with patch.dict(fn.__globals__, {"endpoint": lambda *_: None, "workdir": lambda *_,**_kw: None,
                                              "front_dir": lambda *_,**_kw: None}):
                source, _ = fn(cfg, doc, "test")
                self.assertEqual(source, native)
                self.assertTrue(legacy.is_dir())
                self.assertFalse(native.exists())
                native.symlink_to(legacy, target_is_directory=True)
                with self.assertRaises(ValueError):
                    fn(cfg, doc, "test")
                self.assertTrue(legacy.is_dir())

if __name__ == "__main__":
    unittest.main()
