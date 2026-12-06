"""Synthetic TEST-only initializer; fixture API and training keys stay local."""
import json
import os
from pathlib import Path
import stat
import subprocess


source = Path("/run/input.json")
info = source.stat()
assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == 0
config = json.loads(source.read_text())
synthetic = config.get("mode") == "synthetic-test-only"
if synthetic:
    assert set(config) == {"mode", "environments"}
    assert config["environments"] == ["configured-release-base-test", "configured-release-visual-test"]
os.umask(0o077)


def key(path):
    if not path.exists():
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)],
                       check=True, capture_output=True, timeout=10)
    return path.with_suffix(".pub").read_text().split()[:2]


def install(path, value, mode):
    if path.exists():
        assert path.read_text() == value and stat.S_IMODE(path.stat().st_mode) == mode
    else:
        path.write_text(value)
        path.chmod(mode)


material = Path("/material")
proof = Path("/proof")
if synthetic:
    host = key(material / "host")
    for product, name in (("base", "assertion-cfg-base-test-deploy"),
                          ("visual", "assertion-cfg-vis-test-deploy")):
        public = key(proof / product)
        install(material / name, "restrict " + " ".join(public) + "\n", 0o644)
    install(proof / "known_hosts", "[127.0.0.1]:22222 " + " ".join(host) + "\n", 0o600)
    print("Synthetic TEST identities and pin ready")
else:
    from stage_test import prepare
    host_key = config.pop("receiver_host_key")
    config.pop("broker", None)
    if config.pop("registration_mode", "candidate") not in ("candidate", "register-test-target"):
        raise ValueError("unexpected registration mode")
    host_path = material / "host"
    install(host_path, host_key.rstrip() + "\n", 0o600)
    public_host = subprocess.run(
        ["/usr/bin/ssh-keygen", "-y", "-f", str(host_path)],
        check=True, capture_output=True, text=True, timeout=10,
    ).stdout.split()[:2]
    _, candidates = prepare(config)
    for kind, name in (("base", "assertion-cfg-base-test-deploy"),
                       ("visual", "assertion-cfg-vis-test-deploy")):
        item, pin, public = candidates[f"configured-release-{kind}-test"]
        if str(item["ssh_port"]) != "22222" or pin.split() != public_host:
            raise ValueError("TEST bundle does not match the receiver port and host key")
        install(material / name, "restrict " + public.decode("ascii") + "\n", 0o644)
    print("TEST identities and host pin verified", flush=True)
