"""Render the optional stage-specific native filter without starting systemd."""
import argparse
import hashlib
import re
from pathlib import Path, PurePosixPath

def path(value):
    if not re.fullmatch(r"/(?:[a-zA-Z0-9_.-]+/)*[a-zA-Z0-9_.-]+", value) or any(
            s in {".", ".."} for s in value.split("/")):
        raise argparse.ArgumentTypeError("expected an absolute canonical path without spaces")
    return PurePosixPath(value)

def render(front, native, workspace, uid, gid, *, stage="test", gateway_revision=None):
    if stage not in ("test", "prod"):
        raise ValueError("expected explicit Base stage")
    gateway = "/opt/craft-codex-filter/gateway.py"
    if gateway_revision is not None:
        if (stage != "test" or type(gateway_revision) is not str
                or re.fullmatch(r"[0-9a-f]{40}", gateway_revision) is None):
            raise ValueError("expected a full lowercase Git commit SHA for Base TEST only")
        gateway = f"/opt/craft-codex-filter/test-revisions/{gateway_revision}/gateway.py"
    service_name = f"craft-codex-base-{stage}"
    label = stage.upper()
    if tuple(front.parts[-4:]) != (f"runtime-{stage}", "base", "codex", "app-server.sock"):
        raise ValueError(f"expected only the dedicated Base {label} path")
    if not str(native).startswith(("/run/", "/tmp/")) or native.name != "app-server.sock":
        raise ValueError("expected native Codex local rendezvous")
    if not str(workspace).startswith("/var/lib/") or not workspace.name.startswith(f"{service_name}-"):
        raise ValueError(f"expected dedicated Base {label} workspace under /var/lib")
    if not 1 <= uid <= 60000 or not 1 <= gid <= 60000 or uid == 10000:
        raise ValueError("expected separate unprivileged provider account")
    fingerprint = hashlib.sha256(str(native).encode()).hexdigest()
    upstream = f"/tmp/codex-daemon-{uid}/{fingerprint}"
    sock = f"""[Unit]
Description=Private Base {label} Codex socket
Before={service_name}.service

[Socket]
ListenStream={front}
Service={service_name}.service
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
Description=Restricted native Codex API for Base {label}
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
ExecStart=/opt/craft-codex-filter/venv/bin/python3 -I -B {gateway} --socket-activation --listen {front} --workdir {workspace} --upstream {upstream}
"""
    return {f"{service_name}.socket": sock, f"{service_name}.service": unit}

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stage", choices=("test", "prod"), default="test")
    p.add_argument("--gateway-revision", help="optional immutable Base TEST gateway commit SHA")
    p.add_argument("--front", required=True, type=path)
    p.add_argument("--native-rendezvous", required=True, type=path)
    p.add_argument("--workdir", required=True, type=path)
    p.add_argument("--uid", required=True, type=int)
    p.add_argument("--gid", required=True, type=int)
    p.add_argument("--out", required=True, type=Path)
    a = p.parse_args()
    try:
        files = render(a.front,a.native_rendezvous,a.workdir,a.uid,a.gid,stage=a.stage, gateway_revision=a.gateway_revision)
        if not a.out.is_dir() or any((a.out/n).exists() or (a.out/n).is_symlink() for n in files):
            raise ValueError("expected fresh, existing output directory")
        for name, content in files.items():
            with (a.out / name).open("x") as f:
                f.write(content)
    except (OSError, ValueError) as e:
        raise SystemExit(str(e)) from None

if __name__ == "__main__":
    main()
