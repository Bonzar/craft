"""Launch the existing Collector with a systemd-decrypted, per-instance credential."""
import os
from pathlib import Path
import re
import sys

COLLECTOR = "/usr/local/bin/otelcol-contrib"


def prepare(lane, args, env):
    if lane not in ("test", "prod"):
        raise ValueError
    directory = Path(env["CREDENTIALS_DIRECTORY"])
    if not directory.is_absolute():
        raise ValueError
    name = f"monium-logs-{lane}"
    path = directory / name
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        raw = handle.read(256)
    if not re.fullmatch(rb"MONIUM_[A-Za-z0-9_-]{12,128}\n?", raw):
        raise ValueError
    out = dict(env)
    out["MONIUM_LOGS_APPLICATION_KEY"] = raw.rstrip(b"\n").decode("ascii")
    return [COLLECTOR, *args], out


if __name__ == "__main__":
    try:
        argv, env = prepare(sys.argv[1], sys.argv[2:], os.environ)
        os.execve(COLLECTOR, argv, env)
    except (KeyError, ValueError, OSError, IndexError):
        sys.exit("Collector credential unavailable")
