"""Admit the two Manager-owned UNIX gateway lanes; never expose provider access to Base."""
import hashlib
import json
import re
import stat
from pathlib import Path

PROVIDER_MOUNT = Path("/run/craft-native-provider")
INPUTS = Path("/run/craft-runtime")
BASE_ID = 10000
FRONT = "app-server.sock"
PATH = re.compile(r"/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\Z")


def require(ok):
    if not ok:
        raise ValueError("native gateway layout rejected")


def canonical(path):
    require(path.is_absolute() and str(path.resolve(strict=True)) == str(path))
    return path.lstat()


def physical(spec):
    require(type(spec) is dict and set(spec) == {"uid", "gid", "rendezvous"})
    uid, gid, logical = (spec[k] for k in ("uid", "gid", "rendezvous"))
    require(all(type(n) is int and 1 <= n <= 60000 and n != BASE_ID for n in (uid, gid)))
    require(type(logical) is str and len(logical) <= 512 and PATH.fullmatch(logical))
    require(logical.startswith(("/tmp/", "/run/")) and Path(logical).name == FRONT)
    parent = Path(f"/tmp/codex-daemon-{uid}")
    name = hashlib.sha256(logical.encode()).hexdigest()
    return uid, gid, parent, name


def private_socket(path, uid, gid=None):
    meta = canonical(path)
    require(stat.S_ISSOCK(meta.st_mode) and meta.st_uid == uid
            and (gid is None or meta.st_gid == gid) and stat.S_IMODE(meta.st_mode) == 0o600)
    return meta


def endpoint(parent, name, uid):
    meta = canonical(parent)
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == uid and stat.S_IMODE(meta.st_mode) == 0o700)
    path = parent / name
    private_socket(path, uid)
    return path


def front_dir(directory, *, missing=False):
    if not directory.exists() and not directory.is_symlink() and missing:
        return
    meta = canonical(directory)
    require(stat.S_ISDIR(meta.st_mode) and (meta.st_uid, meta.st_gid) == (BASE_ID, BASE_ID)
            and stat.S_IMODE(meta.st_mode) == 0o700)
    require({p.name for p in directory.iterdir()} <= {FRONT})
    if (directory / FRONT).exists() or (directory / FRONT).is_symlink():
        private_socket(directory / FRONT, BASE_ID, BASE_ID)


def workdir(runtime, stage, *, verify_on_host):
    service = json.loads(runtime.read_text()).get("service")
    require(type(service) is dict and service.get("capture_app_server_socket") == "/run/craft-base-model/" + FRONT)
    raw = service.get("capture_app_server_workdir")
    require(type(raw) is str and len(raw) <= 160 and PATH.fullmatch(raw)
            and raw.startswith(f"/var/lib/craft-codex-base-{stage}-") and Path(raw).parent == Path("/var/lib"))
    path = Path(raw)
    if verify_on_host:
        meta = canonical(path)
        require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0
                and stat.S_IMODE(meta.st_mode) == 0o555 and not any(path.iterdir()))
    return raw


def lanes(cfg):
    enabled = tuple(s for s in ("test", "prod") if s + "_lane" in cfg)
    require(enabled and all(s in cfg for s in enabled))
    return enabled


def host_inputs(config, cfg, stage, *, create=False):
    require(stage in lanes(cfg))
    uid, _gid, parent, name = physical(cfg["native_gate"])
    endpoint(parent, name, uid)
    base = config.parent / ("runtime-" + stage) / "base"
    canonical(base)
    workdir(base / "settings.json", stage, verify_on_host=True)
    frontend = base / "manager-codex"  # never adopt or overwrite systemd's original codex directory
    front_dir(frontend, missing=True)
    legacy = base / "codex"
    peer = config.parent / ("runtime-" + ("prod" if stage == "test" else "test")) / "base" / "manager-codex"
    if frontend.exists():
        require(not legacy.exists() or not frontend.samefile(legacy))
        require(not peer.exists() or not frontend.samefile(peer))
    if create and not frontend.exists():
        import os
        frontend.mkdir(mode=0o700)
        try:
            os.chown(frontend, BASE_ID, BASE_ID)
        except BaseException:
            frontend.rmdir()
            raise
        front_dir(frontend)
    return frontend, parent


def prepare(config, rendered, existing, stages):
    """Refuse changes to active Web ingress or incomplete lane sets before staging sockets."""
    doc = json.loads(config.read_text())
    if "native_gate" not in doc:
        return
    require(tuple(stages) == lanes(doc))
    if existing:
        for stage in stages:
            live = config.parent / ("runtime-" + stage) / "ingress-tls" / "nginx.conf"
            new = rendered / (stage + ".owner-https.conf")
            if not live.is_file() or live.read_bytes() != new.read_bytes():
                raise ValueError("In-place Manager upgrade refuses different browser ingress")
    for stage in stages:
        host_inputs(config, doc, stage, create=True)
