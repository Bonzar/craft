"""Audit the integrated gateway as an exact, regular file in the saved image."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "coolify/bootstrap/manager"
INSTALLED = "usr/local/lib/craft-manager/native-gate/gateway.py"


def add(archive, name, content):
    info = tarfile.TarInfo(name)
    if content is None:
        info.type = tarfile.SYMTYPE
        info.linkname = "fixture"
        archive.addfile(info)
    else:
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))


def tar_bytes(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        for name, content in entries:
            add(archive, name, content)
    return buf.getvalue()


class ManagerAudit(unittest.TestCase):
    def test_exact_gateway_and_excluded_runtime_files(self):
        good = (INSTALLED, (SOURCE / "native-gate/gateway.py").read_bytes())
        dependencies = [
            (f"usr/local/lib/craft-manager/native-gate/{name}", (SOURCE / "native-gate" / name).read_bytes())
            for name in ("supervisor.py",)
        ] + [(name, (SOURCE / "native-gate-layout.py").read_bytes()) for name in (
            "usr/local/lib/craft-manager/native-gate/layout.py",
            "usr/local/share/craft-manager/bootstrap/manager/native-gate-layout.py",
        )] + [(f"usr/local/share/craft-manager/bootstrap/manager/{name}", (SOURCE / name).read_bytes())
              for name in ("vpc-return-policy.py", "verify-vpc-rollout.py")]
        cases = {
            "exact": ([good], 0),
            "absent": ([], 2),
            "modified": ([(INSTALLED, b"not the released source")], 2),
            "duplicate": ([good, good], 2),
            "symlink": ([(INSTALLED, None)], 2),
            "retired_launcher": ([good, ("usr/local/share/craft-manager/bootstrap/manager/"
                                        "test-gate-systemd-host.py", b"removed")], 2),
            "runtime": ([good, (str(Path(INSTALLED).with_name("prod-runtime.json")), b"fixture")], 2),
        }
        for label, (entries, exit_code) in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                image = Path(tmp) / "image.tar"
                manifest = [{
                    "Config": "image-config",
                    "Layers": ["layer.tar"],
                    "RepoTags": ["craft-platform-manager:craft-platform-manager-v1.2.3"],
                }]
                config = {"history": [], "config": {"Labels": {"org.opencontainers.image.revision": "1" * 40}}}
                image.write_bytes(tar_bytes([
                    ("manifest.json", json.dumps(manifest).encode()),
                    ("image-config", json.dumps(config).encode()),
                    ("layer.tar", tar_bytes(entries + dependencies)),
                ]))
                process = subprocess.run([sys.executable, str(HERE / "audit-local-image.py"), str(image)],
                                         capture_output=True, text=True, check=False)
                self.assertEqual(process.returncode, exit_code, process.stdout + process.stderr)


if __name__ == "__main__":
    unittest.main()
