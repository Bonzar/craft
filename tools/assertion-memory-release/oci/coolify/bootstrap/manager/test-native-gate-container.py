"""Check both installed workers in a fresh local privileged, network-none Manager test container."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve
from websockets.exceptions import ConnectionClosedError

PYTHON = "/opt/craft-manager-gate/bin/python"
GATE = Path("/usr/local/lib/craft-manager/native-gate")
INIT = dict(clientInfo=dict(name="craft-base", version="1"), capabilities=dict(experimentalApi=True))
ROLES = ("test", "prod")
UID = 43501
BASE = 10000
MODEL_SOCKET = "/run/craft-base-model/app-server.sock"


def owner(path, uid, mode):
    os.chown(path, uid, uid)
    path.chmod(mode)


def rpc(ident, method, params):
    return json.dumps(dict(jsonrpc="2.0", id=ident, method=method, params=params))


def drop(uid):
    os.setgroups([])
    os.setgid(uid)
    os.setuid(uid)


def workdir(stage):
    return f"/var/lib/craft-codex-base-{stage}-empty"


def base_path(stage):
    return Path(f"/run/craft-runtime/{stage}/base")


async def provider(sock):
    async def handle(ws):
        async for raw in ws:
            req = json.loads(raw)
            assert req["method"] == "initialize", "a denied request reached synthetic upstream"
            await ws.send(json.dumps(dict(jsonrpc="2.0", id=req["id"],
                    result=dict(userAgent="fixture/0.172.0-alpha.2", secret="not forwarded"))))
    async with unix_serve(handle, str(sock)):
        sock.chmod(0o600)
        await asyncio.Future()


async def client(stage):
    async with unix_connect(str(base_path(stage) / "codex/app-server.sock"), uri="ws://localhost") as ws:
        await ws.send(rpc(1, "initialize", INIT))
        msg = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert msg["result"] == {"userAgent": "codex/0.172.0-alpha.2"}
        await ws.send(rpc(2, "getAuthStatus", {"includeToken": True}))
        try:
            await asyncio.wait_for(ws.recv(), 5)
        except ConnectionClosedError as exc:
            assert exc.rcvd is not None and exc.rcvd.code == 1008
        else:
            raise AssertionError("gateway accepted a denied method")


def child_main():
    assert os.geteuid() == 0 and not Path("/run/craft-manager.json").exists()
    assert set(os.listdir("/sys/class/net")) == {"lo"}, "use --network none"
    original = "/run/fixture-provider/app-server.sock"
    directory = Path("/run/craft-native-provider")
    directory.mkdir(mode=0o700)
    owner(directory, UID, 0o700)
    socket_path = directory / hashlib.sha256(original.encode()).hexdigest()
    for stage in ROLES:
        base = base_path(stage)
        front = base / "codex"
        front.mkdir(parents=True)
        owner(front, BASE, 0o700)
        f = base / "settings.json"
        f.write_text(json.dumps(dict(service=dict(capture_app_server_socket=MODEL_SOCKET,
                                 capture_app_server_workdir=workdir(stage)))))
        owner(f, BASE, 0o600)
    cfg = Path("/run/craft-manager.json")
    cfg.write_text(json.dumps(dict(native_gate=dict(uid=UID, gid=UID, rendezvous=original),
                                   test={}, prod={}, test_lane={}, prod_lane={})))
    cfg.chmod(0o600)
    Path("/run/craft-engine").mkdir(exist_ok=True)
    fake = subprocess.Popen([PYTHON, __file__, "fixture", str(socket_path)], preexec_fn=lambda: drop(UID))
    gate = None
    try:
        until = time.monotonic() + 5
        while not socket_path.exists():
            assert fake.poll() is None and time.monotonic() < until
            time.sleep(0.05)
        gate = subprocess.Popen([PYTHON, "-I", "-B", str(GATE / "supervisor.py"), "run"])
        until = time.monotonic() + 20
        ready = [PYTHON, "-I", "-B", str(GATE / "supervisor.py"), "ready"]
        while subprocess.run(ready, stderr=subprocess.DEVNULL).returncode:
            assert gate.poll() is None and time.monotonic() < until
            time.sleep(0.1)
        witness = json.loads(Path("/run/craft-engine/native-gate.ready").read_text())
        assert set(witness) == set(ROLES) and len(set(witness.values())) == 2
        manager_net = os.readlink("/proc/self/ns/net")
        worker_nets = set()
        for stage, pid in witness.items():
            f = base_path(stage) / "codex/app-server.sock"
            assert (f.stat().st_uid, f.stat().st_gid, f.stat().st_mode & 0o777) == (BASE, BASE, 0o600)
            fields = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines())
            for field in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
                assert int(fields[field], 16) == 0
            assert fields["NoNewPrivs"].strip() == "1" and not fields["Groups"].strip()
            worker_nets.add(os.readlink(f"/proc/{pid}/ns/net"))
            subprocess.run([PYTHON, __file__, "client", stage], preexec_fn=lambda: drop(BASE), check=True)
        assert manager_net not in worker_nets and len(worker_nets) == 2
        assert fake.poll() is None
        print("Both Manager gateway lanes: distinct private sockets, restricted process, native initialize, deny PASS")
    finally:
        if gate and gate.poll() is None:
            gate.send_signal(signal.SIGTERM)
            gate.wait(timeout=5)
        fake.terminate()
        fake.wait(timeout=5)


if __name__ == "__main__":
    if sys.argv[1:2] == ["fixture"]:
        asyncio.run(provider(Path(sys.argv[2])))
    elif sys.argv[1:2] == ["client"]:
        asyncio.run(client(sys.argv[2]))
    elif sys.argv[1:] == ["isolated-container"]:
        child_main()
    else:
        raise SystemExit("Run only inside a fresh disposable Manager container with --network none")
