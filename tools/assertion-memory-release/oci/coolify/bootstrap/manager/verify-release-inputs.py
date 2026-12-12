"""Pin exact files allowed to enter the publication-only manager build."""
from hashlib import sha256
from pathlib import Path
import re

MANAGER = Path(__file__).resolve().parent
OCI = MANAGER.parents[2]
FILES = (
    "coolify/bootstrap/compose.base-test-one-call.yaml",
    "coolify/bootstrap/manager/Dockerfile",
    "coolify/bootstrap/manager/Dockerfile.dockerignore",
    "coolify/bootstrap/manager/gitops/manager_egress.py",
    "coolify/bootstrap/manager/gitops/manager_gitops.py",
    "coolify/bootstrap/manager/gitops/network_config.py",
    "coolify/bootstrap/manager/host-buildkit-gc.json",
    "coolify/bootstrap/manager/manager.sh",
    "coolify/bootstrap/manager/native-gate-layout.py",
    "coolify/bootstrap/manager/native-gate/gateway.py",
    "coolify/bootstrap/manager/native-gate/requirements.txt",
    "coolify/bootstrap/manager/native-gate/supervisor.py",
    "coolify/bootstrap/manager/portainer-manifest.json",
    "coolify/bootstrap/manager/render-test-lane.py",
    "coolify/bootstrap/manager/start.sh",
    "coolify/bootstrap/manager/verify-vpc-rollout.py",
    "coolify/bootstrap/manager/vpc-return-policy.py",
    "portainer-gitops/advance.py",
    "portainer-gitops/bootstrap.py",
)


def verify(rows, root=OCI):
    entries = []
    for line in rows.splitlines():
        if not re.fullmatch(r"[a-f0-9]{64}  [a-zA-Z0-9_./-]+", line):
            raise ValueError("Malformed manager release input")
        digest, rel = line.split("  ", 1)
        entries.append((digest, rel))
    if tuple(rel for _, rel in entries) != FILES:
        raise ValueError("Unexpected manager build context")
    for digest, rel in entries:
        path = root / rel
        if not path.is_file() or path.resolve() != path or sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Manager release input changed: " + rel)


if __name__ == "__main__":
    verify((MANAGER / "release-inputs.sha256").read_text())
