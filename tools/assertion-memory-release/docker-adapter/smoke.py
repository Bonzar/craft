"""Operator-only, ephemeral acceptance fixture. Never an admitted GitHub release."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import uuid

import base_payload
from docker_hook import DockerHook
import release_core
import visual_auth
import visual_policy


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def load_visual_receiver():
    p = Path(__file__).resolve().parents[2]/"assertion-memory-visual/configured-host/receive.py"
    spec = importlib.util.spec_from_file_location("visual_receiver",p)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def archive(files, mode):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode=mode) as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def base_fixture(qa, tag):
    with tarfile.open(qa) as source:
        files = {str(Path(m.name)):source.extractfile(m).read() for m in source if m.isfile()}
    assert "BASE_RELEASE_TAG" not in files
    files["BASE_RELEASE_TAG"] = f"assertion-memory-v0.0.{tag}\n".encode()
    del files["SHA256SUMS"]
    files["SHA256SUMS"] = "".join(f"{digest(v)}  {n}\n" for n,v in sorted(files.items())).encode()
    return archive(files,"w:gz")


def visual_fixture(value):
    files = {"index.html":f"<html>{value}</html>".encode(), "assets/index-fixture.js":b"void 0;",
             "assets/index-fixture.css":b"body{}", "assets/graph.worker-fixture.js":b"void 0;"}
    files["manifest.json"] = (json.dumps({n:digest(v) for n,v in files.items()},
                                         sort_keys=True,separators=(",",":"))+"\n").encode()
    return archive(files,"w")


def reject(action, error):
    try:
        action()
    except (ValueError,RuntimeError) as e:
        if str(e) != error:
            raise
    else:
        raise AssertionError("negative test was accepted")


def fixture(root, product, lane, image):
    releases = root/"releases"
    releases.mkdir(parents=True,mode=0o750)
    state = root/"state"
    state.mkdir(mode=0o700)
    os.chown(state,10000,0)
    control=root/"control"
    control.mkdir(mode=0o750)
    for name,data in {
        "owner-password":secrets.token_urlsafe(24),
        "visual-token":secrets.token_hex(32),
        "base.json":json.dumps(dict(stage=lane,state_directory="/state",public_origin=f"https://{lane}.example",
              browser_port=8891,private_port=8893,private_token_file="/state/mcp-token",service={"provider":"none"})),
    }.items():
        p=control/name
        p.write_text(data+"\n")
        p.chmod(0o640)
    token=state/"mcp-token"
    token.write_text(str(uuid.uuid4())+"\n")
    os.chown(token,10000,0)
    token.chmod(0o600)
    visual_source=Path(__file__).resolve().parents[2]/"assertion-memory-visual/asset-origin.py"
    shutil.copyfile(visual_source,control/"asset-origin.py")
    (control/"asset-origin.py").chmod(0o640)
    return DockerHook(product=product,lane=lane,root=root,state=state,control=control,image=image,
                      probe=Path(__file__).with_name("probe.py"))


def scenario(root, product, lane, image, qa, revision, resources):
    hook = fixture(root,product,lane,image)
    resources.append(hook)
    original = base_fixture(qa,1) if product=="base" else visual_fixture("first")
    failing = base_fixture(qa,2) if product=="base" else visual_fixture("second")
    root = hook.root
    broken=False
    original_key=""
    if product=="visual":
        receiver=load_visual_receiver()
        policy=visual_policy.make_hook(root)
        key=root/"control/signing-key"
        subprocess.run(["/usr/bin/ssh-keygen","-q","-t","ed25519","-N","","-f",str(key)],check=True)
        signers=root/"control/allowed-signers"
        signers.write_text(f"visual-{lane} "+key.with_suffix(".pub").read_text())
        original_key=key.read_text()
        key.unlink()
        key.with_suffix(".pub").unlink()
        signers.chmod(0o600)

    def dispatch(action, release):
        if product=="visual":
            policy(action,release)
        if broken and action=="smoke":
            hook.stop()
            raise RuntimeError("synthetic readiness rejection after Docker restart")
        hook(action,release)

    def deploy(raw, sha=None, requested_lane=lane, requested_revision=revision):
        archive_sha=sha or digest(raw)
        if product=="base":
            if requested_lane!=hook.lane:
                raise ValueError("wrong Base lane")
            return base_payload.deploy(io.BytesIO(raw), requested_revision, archive_sha,
                                       root=root,config=hook.control,hook=dispatch)
        command=f"deploy-visual {requested_lane} {requested_revision} {archive_sha}"
        prefix=visual_auth.sign(command,original_key)
        return receiver.receive(lane,command,io.BytesIO(prefix+raw),verify=visual_auth.verify_frame,
            deploy=lambda stream,expected,root:release_core.deploy(stream,expected,root=root,
                spec=visual_policy.archive_spec(),validate=visual_policy.validate,hook=dispatch,
                retained=visual_policy.retained),command_pattern=visual_auth.COMMAND,
            signers=signers,state=root)["release"]

    reject(lambda:deploy(original,"0"*64),"archive_digest")
    reject(lambda:deploy(original,requested_lane=("prod" if lane=="test" else "test")),
           "wrong Base lane" if product=="base" else "command_denied")
    if product=="base":
        reject(lambda:deploy(original,requested_revision="0"*40),"revision_mismatch")
    assert hook.current() is None and release_core.current_target(root) is None
    identity=deploy(original)
    bound=hook.current()
    assert bound["Config"]["Labels"]["assertion.adapter.release"]==identity
    assert deploy(original)==identity and hook.current()["Id"]==bound["Id"]
    broken=True
    # Fail only the candidate's smoke; restored smoke must execute normally.
    normal_dispatch=dispatch
    prior=identity
    def scoped_dispatch(action, release):
        nonlocal broken
        if action=="restore" or release.name==prior:
            broken=False
        normal_dispatch(action,release)
    dispatch=scoped_dispatch
    reject(lambda:deploy(failing),"synthetic readiness rejection after Docker restart")
    assert Path(release_core.current_target(root)).name==prior
    assert hook.current()["Config"]["Labels"]["assertion.adapter.release"]==prior
    assert not (root/release_core.PENDING).exists()
    if product=="base":
        with contextlib.closing(sqlite3.connect(
                (hook.state/"memory.sqlite3").as_uri()+"?mode=ro",uri=True)) as db:
            assert db.execute("pragma integrity_check").fetchall()==[("ok",)]
            assert db.execute("pragma foreign_key_check").fetchall()==[]
            assert db.execute("select count(*) from memory_assertions").fetchone()==(0,)
    print(product,lane,"activate=PASS repeat_no_restart=PASS rollback=PASS digest_lane=PASS",flush=True)


if __name__=="__main__":
    image,qa,revision=sys.argv[1:]
    assert os.geteuid()==0
    qa=Path(qa)
    resources=[]
    with tempfile.TemporaryDirectory(prefix="craft-docker-adapter-test.",dir="/opt") as temp:
        root=Path(temp)
        try:
            for product in ("base","visual"):
                for lane in ("test","prod"):
                    scenario(root/product/lane,product,lane,image,qa,revision,resources)
            states=[h.state/"memory.sqlite3" for h in resources if h.product=="base"]
            assert len({(p.stat().st_dev,p.stat().st_ino) for p in states})==2
            print("distinct_empty_state=PASS",flush=True)
        finally:
            for h in reversed(resources):
                h.stop()
