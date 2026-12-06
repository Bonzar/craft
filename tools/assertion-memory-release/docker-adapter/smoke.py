"""Operator-only, ephemeral acceptance fixture. Never an admitted GitHub release."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import tarfile
import uuid

from docker_hook import DockerHook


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
