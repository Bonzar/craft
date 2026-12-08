"""Render the optional TEST-only native filter without starting systemd."""
import argparse
import hashlib
import re
from pathlib import Path, PurePosixPath

def path(value):
    if not re.fullmatch(r"/(?:[a-zA-Z0-9_.-]+/)*[a-zA-Z0-9_.-]+", value) or any(
            s in {".", ".."} for s in value.split("/")):
        raise argparse.ArgumentTypeError("expected an absolute canonical path without spaces")
    return PurePosixPath(value)

def render(front, native, workspace, uid, gid):
    if tuple(front.parts[-4:]) != ("runtime-test", "base", "codex", "app-server.sock"):
        raise ValueError("expected only the dedicated Base TEST path")
    if not str(native).startswith(("/run/", "/tmp/")) or native.name != "app-server.sock":
        raise ValueError("expected native Codex local rendezvous")
    if not str(workspace).startswith("/var/lib/") or not workspace.name.startswith("craft-codex-base-test-"):
        raise ValueError("expected dedicated Base TEST workspace under /var/lib")
    if not 1 <= uid <= 60000 or not 1 <= gid <= 60000 or uid == 10000:
        raise ValueError("expected separate unprivileged provider account")
    fingerprint = hashlib.sha256(str(native).encode()).hexdigest()
    upstream = f"/tmp/codex-daemon-{uid}/{fingerprint}"
    sock = f"""[Unit]
Description=Private Base TEST Codex socket
Before=craft-codex-base-test.service

[Socket]
ListenStream={front}
Service=craft-codex-base-test.service
Accept=no
SocketMode=0600
ExecStartPost=/usr/bin/chown --no-dereference 10000:10000 {front}
DirectoryMode=0700
RemoveOnStop=yes
Backlog=16

[Install]
WantedBy=sockets.target
"""
    unit = f"""[Unit]
Description=Restricted native Codex API for Base TEST
After=craft-codex.service

[Service]
Type=simple
User={uid}
Group={gid}
WorkingDirectory=/
UMask=0077
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=no
PrivateDevices=yes
ProtectKernelModules=yes
ProtectKernelTunables=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
ProtectProc=invisible
RestrictAddressFamilies=AF_UNIX
LockPersonality=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
SystemCallArchitectures=native
InaccessiblePaths=-/run/craft-codex-service/bridge
MemoryMax=96M
TasksMax=24
Restart=on-failure
RestartSec=2s
ExecStart=/opt/craft-codex-filter/venv/bin/python3 -I -B /opt/craft-codex-filter/gateway.py --socket-activation --listen {front} --workdir {workspace} --upstream {upstream}
"""
    return {"craft-codex-base-test.socket": sock, "craft-codex-base-test.service": unit}

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--front", required=True, type=path)
    p.add_argument("--native-rendezvous", required=True, type=path)
    p.add_argument("--workdir", required=True, type=path)
    p.add_argument("--uid", required=True, type=int)
    p.add_argument("--gid", required=True, type=int)
    p.add_argument("--out", required=True, type=Path)
    a = p.parse_args()
    try:
        files = render(a.front,a.native_rendezvous,a.workdir,a.uid,a.gid)
        if not a.out.is_dir() or any((a.out/n).exists() or (a.out/n).is_symlink() for n in files):
            raise ValueError("expected fresh, existing output directory")
        for name, content in files.items():
            with (a.out / name).open("x") as f:
                f.write(content)
    except (OSError, ValueError) as e:
        raise SystemExit(str(e)) from None

if __name__ == "__main__":
    main()
