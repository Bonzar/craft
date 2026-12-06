"""Local Docker lifecycle behind a previously admitted release transaction.

This module defines no network endpoint, identity, receipt, or sudo grant.
Only a trusted local deployment controller may instantiate DockerHook.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

import release_core

BOOT_BASE = """IFS= read -r ASSERTION_RUNTIME_OWNER_PASSWORD < /control/owner-password
export ASSERTION_RUNTIME_OWNER_PASSWORD
exec /usr/bin/python3 -m prototypes.assertion_memory.portable_runtime
"""


class DockerHook:
    def __init__(self, *, product, lane, root, state, control, image, probe):
        if os.geteuid() != 0 or product not in ("base", "visual") or lane not in ("test", "prod"):
            raise ValueError("invalid Docker controller scope")
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
            raise ValueError("expected immutable local image ID")
        self.product, self.lane, self.image = product, lane, image
        self.root = self._path(root)
        self.state = self._path(state)
        self.control = self._path(control)
        self.probe = self._path(probe, directory=False)
        for path in (self.root, self.control, self.probe):
            if path.stat().st_uid != 0 or path.stat().st_mode & 0o022:
                raise ValueError("expected root-owned Docker controller input")
        if self.root.name != lane:
            raise ValueError("release root belongs to another lane")
        self.scope = f"assertion.adapter.scope={self.root}"
        namespace = hashlib.sha256(str(self.root).encode()).hexdigest()[:12]
        self.name = f"assertion-{product}-{lane}-{namespace}"

    @staticmethod
    def _path(path, *, directory=True):
        path = Path(path)
        if (not path.is_absolute() or path.resolve(strict=True) != path or "," in str(path)
                or (not path.is_dir() if directory else not path.is_file())):
            raise ValueError("untrusted Docker mount path")
        return path

    @staticmethod
    def mount(source, target, *, writable=False):
        return ["--mount", f"type=bind,src={source},dst={target}" + ("" if writable else ",readonly")]

    @staticmethod
    def docker(*args, check=True):
        return subprocess.run(["/usr/bin/docker", *map(str, args)], check=check,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              timeout=30, env={"PATH": "/usr/bin:/bin", "HOME": "/root"})

    def current(self):
        result = self.docker("container", "ls", "-aq", "--filter", f"label={self.scope}")
        ids = result.stdout.split()
        if not ids:
            return None
        if len(ids) != 1:
            raise ValueError("multiple containers for lane")
        doc = json.loads(self.docker("container", "inspect", ids[0]).stdout)[0]
        if doc["Name"] != "/" + self.name or doc["Image"] != self.image:
            raise ValueError("container ownership mismatch")
        return doc

    def stop(self):
        current = self.current()
        if current is not None:
            if current["State"]["Running"]:
                self.docker("stop", "--time", "5", current["Id"])
            self.docker("rm", current["Id"])

    def start(self, release):
        current = self.current()
        if (current is not None and current["State"]["Running"]
                and current["Config"]["Labels"]["assertion.adapter.release"] == release.name):
            return
        self.stop()
        args = ["run", "--detach", "--pull", "never", "--name", self.name,
                "--label", self.scope, "--label", f"assertion.adapter.release={release.name}",
                "--network", "none", "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--user", "10000:0",
                "--tmpfs", "/tmp:mode=1777", "--env", "HOME=/tmp",
                "--env", "PYTHONDONTWRITEBYTECODE=1",
                *self.mount(self.control, "/control"), *self.mount(self.probe, "/probe.py")]
        if self.product == "base":
            args += [*self.mount(release, "/release"), *self.mount(self.state, "/state", writable=True),
                     "--env", "PYTHONPATH=/release:/kit/deps",
                     "--env", "ASSERTION_RUNTIME_CONFIG=/control/base.json",
                     "--env", f"ASSERTION_RUNTIME_RELEASE={(release/'BASE_RELEASE_TAG').read_text().strip()}",
                     "--env", f"ASSERTION_RUNTIME_GENERATION={release.name.split('-',1)[1]}",
                     "--entrypoint", "/bin/sh", self.image, "-ec", BOOT_BASE]
        else:
            args += [*self.mount(self.root, str(self.root)),
                     "--entrypoint", "/usr/bin/python3", self.image,
                     "/probe.py", "serve-visual", self.lane, str(self.root)]
        self.docker(*args)

    def __call__(self, action, release):
        release = self._path(release)
        if release.parent != self.root/"releases":
            raise ValueError("release outside authorized scope")
        if action == "prepare":
            if self.product == "base":
                revision, digest = release.name.split("-", 1)
                import base_payload
                if base_payload.validate(release, revision, digest) != release.name:
                    raise ValueError("wrong Base release")
                base_payload.require_native_artifact(release)
                if not re.fullmatch(r"assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+\n",
                                    (release/"BASE_RELEASE_TAG").read_text()):
                    raise ValueError("invalid Base release identity")
                model = json.loads((self.control/"base.json").read_text())
                if model.get("stage") != self.lane or model.get("state_directory") != "/state":
                    raise ValueError("wrong Base lane")
                info = self.state.stat()
                if info.st_uid != 10000 or stat.S_IMODE(info.st_mode) != 0o700:
                    raise ValueError("unsafe Base state permissions")
            return
        if action == "stop":
            if release_core.current_target(self.root) is not None:
                raise ValueError("cannot stop an active release")
            self.stop()
            return
        if release_core.current_target(self.root) != str(release):
            raise ValueError("wrong current release")
        if action in ("restart", "restore"):
            self.start(release)
        if action in ("smoke", "restore"):
            for _ in range(30):
                result = self.docker("exec", self.name, "/usr/bin/python3", "/probe.py",
                                     self.product, self.lane, release.name, check=False)
                if result.returncode == 0:
                    return
                time.sleep(.2)
            marker = result.stderr.strip()
            stages = ("dispatch", "revision", "health", "browser_auth", "browser_session",
                      "capabilities", "mcp_auth", "mcp_tools", "visual_current")
            detail = marker if marker in {f"readiness_failed:{stage}" for stage in stages} else "no_probe_marker"
            raise RuntimeError(f"Docker release health failed: {detail}")
        if action not in ("restart", "restore", "smoke"):
            raise ValueError("unknown release action")
