"""Check the sealed, Docker-saved Manager archive without starting its entrypoint."""
from pathlib import Path
import json
import os
import runpy
import runpy
import shlex
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
PREFIX = "usr/local/share/craft-manager/bootstrap/manager/"
ACTIVATION = ("test-gate-activation-journal.py", "test-gate-activation-state.py", "test-gate-cold-authority.py", "test-gate-systemd-host.py")
FILES = ("start.sh", "plan-test-gate-capsule.py", "manager-test-gate-capsule.py", *ACTIVATION)


def copy_closure(archive, root):
    with tarfile.open(archive, "r:gz") as saved:
        with saved.extractfile("manifest.json") as f:
            images = json.load(f)
        if len(images) != 1:
            raise ValueError("Expected exactly one saved Manager image")
        found = {}
        for layer in images[0]["Layers"]:
            with saved.extractfile(layer) as f, tarfile.open(fileobj=f, mode="r|*") as stream:
                for member in stream:
                    path = member.name.removeprefix("./")
                    if not path.startswith(PREFIX):
                        continue
                    name = path[len(PREFIX):]
                    if name not in FILES:
                        continue
                    if name in found or not member.isfile() or not 0 < member.size < 256 * 1024:
                        raise ValueError("Unexpected packaged planner member")
                    found[name] = stream.extractfile(member).read()
        if set(found) != set(FILES):
            raise ValueError("Incomplete packaged planner dependency closure")
    target = root / PREFIX
    target.mkdir(parents=True)
    for name, data in found.items():
        if data != (HERE / name).read_bytes():
            raise ValueError("Packaged planner bytes differ from release source")
        with (target / name).open("xb") as f:
            f.write(data)
    return target


def exercise(target, temp):
    # Run the exact extracted launcher. Interpose only on the test interpreter
    # to supply offline trust and installed-system witnesses; no host calls.
    fixture = temp / "fixture"
    fixture.write_text(
        "import json, runpy, sys\n"
        "from unittest.mock import patch\n"
        "d=runpy.run_path(sys.argv[1]); sys.argv=sys.argv[1:]\n"
        "f=runpy.run_path(" + repr(str(HERE / "test-plan-test-gate-capsule.py")) + ")['Plan'](); f.setUp()\n"
        "g=d['plan'].__globals__; check=d['check_installed']\n"
        "with patch.dict(g, {'guarded_bytes':lambda *a,**k:json.dumps(f.p).encode(),\n"
        " 'verify_release':lambda *a:None, 'check_installed':lambda p:check(p,read=f.disk.__getitem__,\n"
        " loaded=f.fields.__getitem__,socket_witness=lambda _:None,marker=lambda _:False),\n"
        " 'run':lambda *a:(_ for _ in ()).throw(AssertionError('real subprocess prohibited'))}):\n"
        " raise SystemExit(d['main']())\n"
    )
    python = temp / "python3"
    python.write_text(f'#!/bin/sh\nset -eu\n[ "$1" = -B ]; shift\nexec {shlex.quote(sys.executable)} -I -B {shlex.quote(str(fixture))} "$@"\n')
    python.chmod(0o700)
    env = dict(PATH=str(temp)+":"+os.defpath, CRAFT_TEST_GATE_PIN_FILE="/fixture/pin",
               CRAFT_TEST_GATE_RELEASE_DIR="/fixture/assets")
    result = subprocess.run(["bash",str(target / "start.sh"),"--plan-test-gate-capsule"],
                            env=env,capture_output=True,timeout=10)
    if result.returncode != 20 or json.loads(result.stdout) != {
        "activation":"blocked_no_authoritative_test_session_drain", "candidate":"verified", "installed":"unchanged"
    }:
        raise ValueError("Packaged TEST planner did not fail closed after fixture preflight")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as td:
        temp = Path(td)
        target=copy_closure(Path(sys.argv[1]), temp)
        exercise(target,temp)
        for name in ACTIVATION:
            loaded=runpy.run_path(str(target/name))
            if not loaded:
                raise ValueError("Missing TEST activator support")
        # The extracted entrypoint cannot silently fall back to the regular
        # Manager path or invent authorization if the protected inputs do not exist.
        binaries=temp/"trusted-interpreter"
        binaries.mkdir()
        (binaries/"python3").symlink_to(Path(sys.executable).resolve())
        env=dict(PATH=str(binaries)+":"+os.defpath,
                 CRAFT_TEST_GATE_PIN_FILE=str(temp/"absent.pin"),
                 CRAFT_TEST_GATE_RELEASE_DIR=str(temp/"absent.release"),
                 CRAFT_TEST_GATE_COLD_GRANT_FILE=str(temp/"absent.grant"))
        for operation in ("apply","recover"):
            denied=subprocess.run(["bash",str(target/"start.sh"),f"--{operation}-test-gate-capsule"],
                                  env=env,capture_output=True,timeout=10)
            if denied.returncode!=2 or json.loads(denied.stderr)!={"stage":"test","activation":"blocked_review_exact_host_state"}:
                raise ValueError("Packaged TEST host activator did not reject missing authority")

    print("Packaged TEST planner: exact closure and fail-closed read-only launch verified")
