"""Opt-in operator materializer; never prints credentials or starts/reloads units."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

ENTRY = "MONIUM_LOGS_APPLICATION_KEY"
SECRETS = {"test": "e6q3e132c0eae84mei40", "prod": "e6qlsfjt1038kn9hq35k"}
PROFILES = {lane: f"assertion-monium-logs-{lane}" for lane in SECRETS}
YC = "/usr/local/bin/yc"
ROOT = Path("/run/assertion-monium-lockbox")
CONFIG = Path("/etc/assertion-monium/logs-lockbox-v1.json")


def bindings(doc):
    if not isinstance(doc, dict) or set(doc) != {"schema", "versions"} or doc["schema"] != "monium-logs-lockbox/v1":
        raise ValueError
    vs = doc["versions"]
    if not isinstance(vs, dict) or set(vs) != set(SECRETS):
        raise ValueError
    if any(not isinstance(v, str) or not re.fullmatch(r"[a-z0-9]{20}", v) for v in vs.values()):
        raise ValueError
    if len(set(vs.values())) != len(SECRETS):
        raise ValueError
    return vs


def get_key(lane, version, execute=subprocess.run):
    args = [YC, "--profile", PROFILES[lane], "lockbox", "payload", "get",
            "--id", SECRETS[lane], "--version-id", version, "--key", ENTRY]
    child = execute(args, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, timeout=12,
                    env={"HOME": "/root", "PATH": "/usr/bin:/bin", "LANG": "C"})
    if child.returncode or not re.fullmatch(rb"MONIUM_[A-Za-z0-9_-]{12,128}\n?", child.stdout):
        raise ValueError
    return child.stdout.rstrip(b"\n")


def secure_dir(path, uid):
    path.mkdir(mode=0o700, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid or stat.S_IMODE(st.st_mode) != 0o700:
        raise ValueError


def stage(doc, root=ROOT, execute=subprocess.run):
    vs = bindings(doc)
    uid = os.geteuid()
    # Obtain both before creating or publishing any files. Files alone are inert.
    keys = {lane: get_key(lane, v, execute) for lane, v in vs.items()}
    if len(set(keys.values())) != len(SECRETS):
        raise ValueError
    secure_dir(root, uid)
    for lane, version in vs.items():
        directory = root / lane
        secure_dir(directory, uid)
        dest = directory / (version + ".env")
        expected = ENTRY.encode("ascii") + b"=" + keys[lane] + b"\n"
        fd, tmp = tempfile.mkstemp(dir=directory)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(expected)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(tmp, dest, follow_symlinks=False)
            except FileExistsError:
                with os.fdopen(os.open(dest, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as existing:
                    st = os.fstat(existing.fileno())
                    if (not stat.S_ISREG(st.st_mode) or st.st_uid != uid or
                        stat.S_IMODE(st.st_mode) != 0o600 or existing.read(256) != expected):
                        raise ValueError
        finally:
            os.unlink(tmp)


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise ValueError
    with os.fdopen(os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as config:
        st = os.fstat(config.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            raise ValueError
        stage(json.loads(config.read(4096)))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("paired Lockbox materialization failed")
    print("Both pinned Collector credentials staged; collectors unchanged")
