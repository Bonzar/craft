"""Fixed TEST-only Docker controller. It exposes Unix sockets only."""
from contextlib import ExitStack
import fcntl
from functools import partial
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import stat
import subprocess
from threading import Thread

import base_payload
from broker import Broker, serve_visual
import configured_base_test_gate as gate
from docker_hook import DockerHook
from github_app import private_file
import release_core
from smoke import load_visual_receiver
import visual_auth
import visual_policy

PIN = "3f9fc8dab79a61f105b0f7746bacca4925a852e5"
SOURCE = Path("/source")


def install(path, value, mode=0o640):
    if path.exists():
        if not path.is_file() or path.is_symlink() or path.read_text() != value:
            raise ValueError("stored controller input differs")
    else:
        with path.open("x") as target:
            target.write(value)
    path.chmod(mode)


def private_dir(path, mode):
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    info = path.stat()
    if path.resolve() != path or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("unsafe controller directory")
    path.chmod(mode)


def main():
    config = json.loads(private_file("/run/input.json"))
    inputs = config["broker"]
    if set(inputs) != {"environment_node_id", "visual_signing_public_key", "public_origin",
                       "owner_password", "visual_read_token"}:
        raise ValueError("unexpected TEST broker fields")
    vm = config["environments"]["configured-release-base-test"]["vm_id"]
    if vm != config["environments"]["configured-release-visual-test"]["vm_id"]:
        raise ValueError("TEST targets do not match")
    policy = gate.Policy(PIN, inputs["environment_node_id"], vm, mode="pinned_wrapper")
    signer = inputs["visual_signing_public_key"].strip().split()
    if len(signer) != 2 or signer[0] != "ssh-ed25519":
        raise ValueError("Visual signer must be one ED25519 public key")
    subprocess.run(["/usr/bin/ssh-keygen", "-lf", "/dev/stdin"],
                   input=" ".join(signer) + "\n", text=True, capture_output=True, check=True)
    work = Path(os.environ["TEST_STATE_ROOT"])
    private_dir(work, 0o750)
    lock = os.open(work / "broker.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    image = subprocess.check_output(
        ["/usr/bin/docker", "image", "inspect", "--format", "{{.Id}}", os.environ["INFRA_IMAGE"]],
        text=True, timeout=10,
    ).strip()
    probe = work / "probe.py"
    install(probe, (SOURCE / "tools/assertion-memory-release/docker-adapter/probe.py").read_text())
    hooks = {}
    for product in ("base", "visual"):
        root = work / product / "test"
        control = root / "control"
        private_dir(root / "releases", 0o750)
        private_dir(control, 0o750)
        state = root / "state"
        state.mkdir(mode=0o700, exist_ok=True)
        if state.resolve() != state or state.stat().st_uid not in (0, 10000):
            raise ValueError("unsafe TEST state")
        os.chown(state, 10000, 0)
        state.chmod(0o700)
        hooks[product] = DockerHook(product=product, lane="test", root=root, state=state,
                                    control=control, image=image, probe=probe)
    base, visual = hooks["base"], hooks["visual"]
    from prototypes.assertion_memory.browser_api.auth import validate_public_origin
    validate_public_origin(inputs["public_origin"])
    for field in ("owner_password", "visual_read_token"):
        if not isinstance(inputs[field], str) or len(inputs[field]) < 20 or any(c.isspace() for c in inputs[field]):
            raise ValueError("invalid TEST credential format")
    install(base.control / "owner-password", inputs["owner_password"] + "\n")
    install(base.control / "base.json", json.dumps({
        "stage": "test", "state_directory": "/state", "public_origin": inputs["public_origin"],
        "browser_port": 8891, "private_port": 8893, "private_token_file": "/state/mcp-token",
        "service": {"provider": "none"},
    }, sort_keys=True) + "\n")
    token = base.state / "mcp-token"
    if not token.exists():
        install(token, secrets.token_urlsafe(32) + "\n", 0o600)
        os.chown(token, 10000, 0)
    install(visual.control / "visual-token", inputs["visual_read_token"] + "\n")
    install(visual.control / "asset-origin.py", (SOURCE / "tools/assertion-memory-visual/asset-origin.py").read_text())
    allowed = visual.control / "allowed-signers"
    install(allowed, "visual-test " + " ".join(signer) + "\n", 0o600)

    def base_receive(stream):
        def deploy(revision, digest, body):
            return base_payload.deploy(body, revision, digest, root=base.root, config=base.control, hook=base)
        with sqlite3.connect(work / "nonce.sqlite3", timeout=3) as db:
            return gate.receive(stream, policy, gate.Ledger(db), deploy)

    def visual_deploy(stream, digest, *, root):
        pointer_hook = visual_policy.make_hook(root)
        def activate(action, release):
            pointer_hook(action, release)
            visual(action, release)
        return release_core.deploy(stream, digest, root=root, spec=visual_policy.archive_spec(),
                                   validate=visual_policy.validate, hook=activate, retained=visual_policy.retained)

    receive_visual = partial(serve_visual, receiver=load_visual_receiver(), lane="test",
                             signers=allowed, deploy=visual_deploy, verify=visual_auth.verify_frame,
                             pattern=visual_auth.COMMAND, state=visual.root)
    os.umask(0o077)
    with ExitStack() as stack:
        servers = []
        for name, uid, receive in (("base-test", 10000, base_receive), ("visual-test", 10001, receive_visual)):
            path = Path("/broker") / (name + ".sock")
            if path.is_socket() and path.lstat().st_uid == 0:
                path.unlink()
            server = stack.enter_context(Broker(path, uid, uid, receive))
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            servers.append((server, thread))
        print("TEST broker ready: Base OIDC and Visual signature endpoints", flush=True)
        try:
            signal.sigwait({signal.SIGTERM, signal.SIGINT})
        finally:
            for server, thread in servers:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGINT})
    main()
