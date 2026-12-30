"""Package the private directory locally and atomically publish a user CLI."""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import zipfile


def pack(directory):
    from delivery import validate
    config = validate(json.loads(Path(directory).read_text()))
    data = io.BytesIO()
    data.write(b"#!/usr/bin/python3 -I\n")
    with zipfile.ZipFile(data, "a", zipfile.ZIP_DEFLATED) as pkg:
        for name, contents in [("__main__.py", Path(__file__).with_name("delivery.py").read_bytes()),
                               ("directory.json", json.dumps(config, ensure_ascii=False,
                                                             sort_keys=True).encode())]:
            pkg.writestr(zipfile.ZipInfo(name), contents, compress_type=zipfile.ZIP_DEFLATED)
    return data.getvalue()


def publish(payload, expected):
    if not re.fullmatch("[a-f0-9]{64}", expected) or hashlib.sha256(payload).hexdigest() != expected:
        sys.exit("release mismatch")
    os.umask(0o077)
    root = Path.home() / ".local/share/company-handover"
    bindir = Path.home() / ".local/bin"
    for path in (root, bindir):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022:
            sys.exit("unsafe installation directory")
    current = bindir / "company-handover"
    if os.path.lexists(current) and (not current.is_symlink() or current.resolve().parent != root):
        sys.exit("unmanaged client exists")
    dest = root / (expected + ".pyz")
    if dest.is_symlink():
        sys.exit("unsafe target")
    if dest.exists():
        if dest.read_bytes() != payload:
            sys.exit("conflict")
        subprocess.run([str(dest), "check"], check=True)
    else:
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            candidate = Path(tmp) / "release"
            candidate.write_bytes(payload)
            candidate.chmod(0o700)
            subprocess.run([str(candidate), "check"], check=True)
            os.replace(candidate, dest)
    with tempfile.TemporaryDirectory(dir=bindir) as tmp:
        link = Path(tmp) / "client"
        link.symlink_to(dest)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            previous = current.resolve().stem if current.is_symlink() else "none"
            os.replace(link, current)
        finally:
            os.close(fd)
    print("installed", expected, "previous", previous)


def deploy(file, config, expected):
    payload = Path(file).read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected:
        sys.exit("local package does not match tested release")
    # The remote installer never writes the installer itself to the host.
    installer = Path(__file__).read_text()
    command = shlex.join(["python3", "-I", "-c", installer, "install", expected])
    subprocess.run(["ssh", "-F", config, "craft-vm", command], input=payload, check=True)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "pack":
        if sys.flags.isolated:
            # Only local packing imports the sibling. Remote install runs via -c.
            sys.path.insert(0, str(Path(__file__).resolve().parent))
        data = pack(sys.argv[2])
        os.umask(0o077)
        with open(sys.argv[3], "xb") as out:
            out.write(data)
        print(hashlib.sha256(data).hexdigest())
    elif len(sys.argv) == 3 and sys.argv[1] == "install":
        publish(sys.stdin.buffer.read(1024 * 1024), sys.argv[2])
    elif len(sys.argv) == 5 and sys.argv[1] == "deploy":
        deploy(*sys.argv[2:])
    else:
        sys.exit("Use pack DIRECTORY FILE, deploy FILE SSH_CONFIG SHA256 or install SHA256 < FILE")
