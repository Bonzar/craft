"""Package the private directory locally and atomically publish a user CLI."""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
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


def check_base(base):
    if base != "none" and not re.fullmatch(r"[a-f0-9]{64}\.(?:legacy|[a-f0-9]{32})", base):
        sys.exit("expected the verified activation or none for first install")


def active_release(current, root):
    """Called under the activation lock. A broken link is not an empty install."""
    if not os.path.lexists(current):
        if any(root.glob("*.pyz")) or any(root.glob(".active-*")):
            sys.exit("missing active link. Reconcile the installation")
        return "none", None
    if not current.is_symlink():
        sys.exit("unmanaged client exists")
    target = Path(os.readlink(current))
    # One atomic rename publishes both the package and a fresh activation
    # identity. The immutable package may be reused, the activation may not.
    generation = "legacy"
    if target.parent == root and re.fullmatch(r"\.active-[a-f0-9]{32}", target.name):
        if not target.is_symlink():
            sys.exit("cannot verify the active link")
        generation = target.name.removeprefix(".active-")
        target = Path(os.readlink(target))
    if target.parent != root or target.is_symlink() or not target.is_file():
        sys.exit("cannot verify the active client")
    data = target.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if target.name != digest + ".pyz":
        sys.exit("active package mismatch")
    return digest + "." + generation, data


def current_base():
    """Read only the coherent, non-personal baseline before preparing a change."""
    root = Path.home() / ".local/share/company-handover"
    current = Path.home() / ".local/bin/company-handover"
    if not os.path.lexists(root) and not os.path.lexists(current):
        return "none"
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        return active_release(current, root)[0]
    finally:
        os.close(fd)


def activate(link, current, dest, previous):
    # The intermediate link never changes. Old compose windows still resolve
    # to the canonical .pyz and are pinned to their original bin link.
    generation = secrets.token_hex(16)
    marker = dest.parent / (".active-" + generation)
    link.symlink_to(marker)
    marker.symlink_to(dest)
    try:
        os.replace(link, current)
    except OSError:
        marker.unlink()
        raise
    if previous != "none" and not previous.endswith(".legacy"):
        # Only the validated, retired pointer. Keep the package for rollback.
        try:
            (dest.parent / (".active-" + previous.split(".")[1])).unlink()
        except OSError:
            print("retired activation link needs cleanup", file=sys.stderr)
    return generation


def contact_hash(directory):
    encoded = json.dumps(directory, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def parts(payload):
    """Inspect the package as data. The old release is never executed."""
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            if sorted(archive.namelist()) != ["__main__.py", "directory.json"]:
                raise ValueError
            contacts = json.loads(archive.read("directory.json"))
            return archive.read("__main__.py"), contact_hash(contacts)
    except (ValueError, OSError, RuntimeError, zipfile.BadZipFile):
        sys.exit("cannot verify release contents")


def check_transition(previous, payload, contacts):
    code, directory = parts(payload)
    if previous is None:
        if contacts is not None:
            sys.exit("cannot update contacts on first install")
        return
    prior_code, prior_directory = parts(previous)
    if contacts is None:
        if directory != prior_directory:
            sys.exit("code updates and rollbacks must preserve the active directory")
    elif code != prior_code or contacts != directory or prior_directory == directory:
        sys.exit("expected only the reviewed contact change")


def publish(payload, expected, base, contacts=None):
    check_base(base)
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
    dest = root / (expected + ".pyz")
    with tempfile.TemporaryDirectory(dir=root) as staging, tempfile.TemporaryDirectory(dir=bindir) as tmp:
        candidate = Path(staging) / "release"
        candidate.write_bytes(payload)
        candidate.chmod(0o700)
        subprocess.run([str(candidate), "check"], check=True)
        link = Path(tmp) / "client"
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # A switch waiting behind a call or another install could run
            # after the operator's checked window, even on the same base.
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                sys.exit("delivery or installation busy. Skip this window and recheck before retrying")
            # A concurrent change may have removed a recipient after packing.
            # Compare and switch under the same lock used to admit messages.
            previous, installed = active_release(current, root)
            if previous != base:
                sys.exit("active release changed. Re-read the directory and rebuild")
            if previous.endswith(".legacy") and installed != payload:
                sys.exit("pin the unchanged legacy client before preparing any changes")
            check_transition(installed, payload, contacts)
            if dest.is_symlink():
                sys.exit("unsafe target")
            if dest.exists():
                if not dest.is_file() or dest.read_bytes() != payload or not os.access(dest, os.X_OK):
                    sys.exit("conflict")
            else:
                os.replace(candidate, dest)
            generation = activate(link, current, dest, previous)
        finally:
            os.close(fd)
    print("installed", expected + "." + generation, "previous", previous)


def remote(config, *args, payload=b""):
    installer = Path(__file__).read_text()
    command = shlex.join(["python3", "-I", "-c", installer, *args])
    subprocess.run(["ssh", "-F", config, "craft-vm", command], input=payload, check=True)


def deploy(file, config, expected, base, *, active=None, snapshot=None):
    check_base(base)
    payload = Path(file).read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected:
        sys.exit("local package does not match tested release")
    if base.endswith(".legacy") and base != expected + ".legacy":
        sys.exit("pin the unchanged legacy client before preparing any changes")
    options = []
    if active is not None or snapshot is not None:
        from roster import reviewed_change
        if active is None or snapshot is None or base == "none":
            sys.exit("expected current package and reviewed employee snapshot")
        try:
            current = Path(active).read_bytes()
            approval = json.loads(Path(snapshot).read_bytes())
            contacts = contact_hash(reviewed_change(approval, current, base))
            check_transition(current, payload, contacts)
        except (KeyError, TypeError, AttributeError, ValueError, OSError, zipfile.BadZipFile):
            sys.exit("cannot confirm the approved contact change")
        options = ["--contacts", contacts]
    # Only the fingerprint travels with a contact change, never the personnel data.
    remote(config, "install", expected, base, *options, payload=payload)


if __name__ == "__main__":
    if sys.flags.isolated and sys.argv[1:2] in (["pack"], ["deploy"]):
        # Remote install runs from stdin data and never imports local modules.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    if sys.argv[1:] == ["current"]:
        print(current_base())
    elif len(sys.argv) == 3 and sys.argv[1] == "inspect":
        remote(sys.argv[2], "current")
    elif len(sys.argv) == 4 and sys.argv[1] == "pack":
        data = pack(sys.argv[2])
        os.umask(0o077)
        with open(sys.argv[3], "xb") as out:
            out.write(data)
        print(hashlib.sha256(data).hexdigest())
    elif len(sys.argv) == 4 and sys.argv[1] == "install":
        publish(sys.stdin.buffer.read(1024 * 1024), sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 6 and sys.argv[1] == "install" and sys.argv[4] == "--contacts":
        publish(sys.stdin.buffer.read(1024 * 1024), sys.argv[2], sys.argv[3], sys.argv[5])
    elif len(sys.argv) == 6 and sys.argv[1] == "deploy":
        deploy(*sys.argv[2:])
    elif len(sys.argv) == 9 and sys.argv[1] == "deploy" and sys.argv[6] == "--contacts":
        deploy(*sys.argv[2:6], active=sys.argv[7], snapshot=sys.argv[8])
    else:
        sys.exit("Use inspect SSH_CONFIG, pack DIRECTORY FILE, deploy FILE SSH_CONFIG SHA256 CURRENT "
                 "[--contacts CURRENT_PACKAGE SNAPSHOT], or install SHA256 CURRENT "
                 "[--contacts REVIEWED_DIGEST] < FILE")
