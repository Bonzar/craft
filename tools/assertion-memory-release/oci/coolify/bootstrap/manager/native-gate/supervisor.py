"""Run the released gateway lanes inside Manager; no TCP socket or provider credentials."""
import argparse
import asyncio
import ctypes
import errno
import importlib.util
import json
import os
from pathlib import Path
import signal
import socket
import stat
import sys
import time

gateway_spec = importlib.util.spec_from_file_location("craft_native_gateway", Path(__file__).with_name("gateway.py"))
gateway = importlib.util.module_from_spec(gateway_spec)
gateway_spec.loader.exec_module(gateway)

LAYOUT = Path(__file__).with_name("layout.py")
spec = importlib.util.spec_from_file_location("craft_gate_layout", LAYOUT)
layout = importlib.util.module_from_spec(spec)
spec.loader.exec_module(layout)
CONFIG = Path("/run/craft-manager.json")
READY = Path("/run/craft-engine/native-gate.ready")
LIBC = ctypes.CDLL(None, use_errno=True)


def errno_call(call, *args):
    if call(*args) != 0:
        raise OSError(ctypes.get_errno(), "gateway sandbox provision failed")


def sandbox(uid, gid):
    # Pathname AF_UNIX sockets continue to work across network namespaces.
    errno_call(LIBC.unshare, 0x40000000)  # CLONE_NEWNET; no IP routes, interfaces or DNS
    cap_last = int(Path("/proc/sys/kernel/cap_last_cap").read_text())
    for cap in range(cap_last + 1):
        errno_call(LIBC.prctl, 24, cap, 0, 0, 0)  # PR_CAPBSET_DROP
    errno_call(LIBC.prctl, 47, 4, 0, 0, 0)  # PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL
    errno_call(LIBC.prctl, 38, 1, 0, 0, 0)  # PR_SET_NO_NEW_PRIVS
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    layout.require(os.getuid() == os.geteuid() == uid and os.getgid() == os.getegid() == gid)


def frontend(path):
    layout.front_dir(path.parent)
    if path.exists():
        prior = layout.private_socket(path, layout.BASE_ID, layout.BASE_ID)
        with socket.socket(socket.AF_UNIX) as check:
            check.settimeout(1)
            if check.connect_ex(str(path)) != errno.ECONNREFUSED:
                raise ValueError("refusing active native gateway frontend")
        current = path.lstat()
        layout.require((current.st_dev, current.st_ino) == (prior.st_dev, prior.st_ino))
        path.unlink()
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.bind(str(path))
        os.chown(path, layout.BASE_ID, layout.BASE_ID)
        os.chmod(path, 0o600)
        sock.listen(16)
        return sock
    except BaseException:
        sock.close()
        raise


def clean(path, identity):
    try:
        current = path.lstat()
        if stat.S_ISSOCK(current.st_mode) and (current.st_dev, current.st_ino) == identity:
            path.unlink()
    except FileNotFoundError:
        pass


def running(config):
    uid, gid, _parent, name = layout.physical(config["native_gate"])
    up = layout.endpoint(layout.PROVIDER_MOUNT, name, uid)
    requested = []
    for stage in layout.lanes(config):
        base = layout.INPUTS / stage / "base"
        root = layout.canonical(base / "codex")
        work = layout.workdir(base / "settings.json", stage, verify_on_host=False)
        requested.append((stage, base / "codex" / layout.FRONT, work, (root.st_dev, root.st_ino)))
    layout.require(len({i[-1] for i in requested}) == len(requested))
    children = {}
    sockets = []
    stopping = False
    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    READY.unlink(missing_ok=True)
    try:
        for stage, path, work, _identity in requested:
            sock = frontend(path)
            meta = path.lstat()
            identity = meta.st_dev, meta.st_ino
            sockets.append((path, identity))
            rd, wr = os.pipe()
            pid = os.fork()
            if pid == 0:
                os.close(rd)
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                try:
                    sandbox(uid, gid)
                    def ready():
                        os.write(wr, b"1")
                        os.close(wr)
                    asyncio.run(gateway.run(str(path), str(up), work, False, listener=sock, ready=ready))
                except BaseException:
                    print(f"native_gate_start_failed stage={stage}", file=sys.stderr, flush=True)
                    os._exit(1)
                os._exit(0)
            os.close(wr)
            sock.close()
            children[pid] = (stage, rd)
        import select
        pending = {rd for _stage, rd in children.values()}
        until = time.monotonic() + 15
        while pending and not stopping:
            wait = until - time.monotonic()
            layout.require(wait > 0)
            ready, _, _ = select.select(list(pending), [], [], min(wait, 0.5))
            for rd in ready:
                layout.require(os.read(rd, 1) == b"1")
                pending.remove(rd)
        if stopping:
            return
        READY.write_text(json.dumps({stage: pid for pid, (stage, _) in children.items()}) + "\n")
        while not stopping:
            pid, _status = os.waitpid(-1, os.WNOHANG)
            if pid:
                children.pop(pid, None)
                raise ValueError("native gateway worker exited")
            time.sleep(0.25)
    finally:
        READY.unlink(missing_ok=True)
        for pid in children:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for pid, (_stage, rd) in children.items():
            os.close(rd)
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
        for path, identity in sockets:
            clean(path, identity)


def check(config):
    entries = json.loads(READY.read_text())
    layout.require(set(entries) == set(layout.lanes(config)))
    for stage, pid in entries.items():
        layout.require(type(pid) is int and pid > 1)
        os.kill(pid, 0)
        layout.private_socket(layout.INPUTS / stage / "base" / "codex" / layout.FRONT,
                              layout.BASE_ID, layout.BASE_ID)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("run", "ready"))
    arg = parser.parse_args()
    try:
        config = json.loads(CONFIG.read_text())
        if "native_gate" in config:
            (running if arg.command == "run" else check)(config)
    except (OSError, ValueError, AttributeError, KeyError):
        raise SystemExit("Manager native gateway not ready") from None


if __name__ == "__main__":
    main()
