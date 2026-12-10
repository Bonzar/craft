"""Deterministic TEST-only companion for the existing signed Manager release."""
import argparse
import gzip
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tarfile

AUTH = runpy.run_path(str(Path(__file__).with_name("coolify") / "bootstrap/manager/manager-test-gate-capsule.py"))
POLICY_PATH = ".github/release-services/manager/test-gate-capsule.json"
FILES = ("gateway.py", "render_systemd.py", "requirements.txt")
TAG = re.compile(r"craft-platform-manager-v(?:0|[1-9][0-9]*)[.](?:0|[1-9][0-9]*)[.](?:0|[1-9][0-9]*)")
PREFIX = "tools/assertion-memory-release/native-codex-gate/"


def _git(repo,*args):
    return subprocess.check_output(
        ["git","--no-replace-objects","-C",str(repo),*args],stderr=subprocess.DEVNULL,timeout=10)


def _blob(repo, source, path, limit, *, optional=False):
    entry = _git(repo,"ls-tree","-z",source,"--",path)
    if optional and not entry:
        return None
    fields = entry.split(b"\0")
    if len(fields) != 2 or fields[1] or b"\t" not in fields[0]:
        raise ValueError("Missing exact TEST capsule source file")
    metadata, found = fields[0].split(b"\t",1)
    mode, kind, blob = metadata.split()
    if mode!=b"100644" or kind!=b"blob" or found!=path.encode():
        raise ValueError("Unexpected TEST capsule source file type")
    pin=blob.decode("ascii")
    size=int(_git(repo,"cat-file","-s",pin))
    if not 0 < size <= limit:
        raise ValueError("Unexpected TEST capsule source size")
    data=_git(repo,"cat-file","blob",pin)
    if len(data)!=size:
        raise ValueError("TEST capsule source size changed")
    return data


def _regular_blob(repo, source, name):
    return _blob(repo,source,PREFIX+name,AUTH["FILE_LIMITS"][name])


def _require_source(repo, source, stage):
    if stage!="test" or not re.fullmatch(r"[0-9a-f]{40}",source):
        raise ValueError("TEST capsule requires an exact protected source and stage")
    if _git(repo,"rev-parse","--verify","HEAD^{commit}").strip()!=source.encode():
        raise ValueError("TEST capsule source does not match checked-out release commit")


def checked_policy(repo, source, stage, tag, env):
    if not TAG.fullmatch(tag) or not all(env.get(k)==v for k,v in {
        "PRODUCT":"manager","GITHUB_REPOSITORY":"Bonzar/craft","GITHUB_EVENT_NAME":"push",
        "GITHUB_REF":"refs/heads/main","GITHUB_REF_PROTECTED":"true","GITHUB_RUN_ATTEMPT":"1",
        "GITHUB_SHA":source,
    }.items()):
        raise ValueError("TEST capsule publication requires exact first protected Manager push")
    _require_source(repo,source,stage)
    raw=_blob(repo,source,POLICY_PATH,4096,optional=True)
    if raw is None:
        return None
    policy=AUTH["json_bytes"](raw)
    if not isinstance(policy,dict) or not isinstance(policy.get("tag"),str) or not TAG.fullmatch(policy["tag"]):
        raise ValueError("Invalid TEST capsule Manager tag policy")
    if policy["tag"]!=tag:
        return None
    if set(policy)!={"tag","schema","stage","files"} or policy["schema"]!=AUTH["SCHEMA"] or policy["stage"]!=stage:
        raise ValueError("Invalid TEST capsule Manager policy scope")
    files={name:_regular_blob(repo,source,name) for name in FILES}
    if policy["files"]!={name:AUTH["sha"](body) for name,body in files.items()}:
        raise ValueError("Protected TEST capsule files do not match the Manager policy")
    return files


def build(repo, source, stage, *, files=None):
    _require_source(repo,source,stage)
    files={name:_regular_blob(repo,source,name) for name in FILES} if files is None else dict(files)
    manifest=dict(schema=AUTH["SCHEMA"],stage="test",source=source,service="craft-codex-base-test.service",
                  socket="craft-codex-base-test.socket",files={name:AUTH["sha"](body) for name,body in files.items()})
    files["manifest.json"]=(json.dumps(manifest,sort_keys=True,separators=(",",":"))+"\n").encode("ascii")
    encoded=io.BytesIO()
    with gzip.GzipFile(fileobj=encoded,filename="",mode="wb",mtime=0,compresslevel=9) as zipped:
        with tarfile.open(fileobj=zipped,mode="w",format=tarfile.USTAR_FORMAT) as tar:
            for name,body in sorted(files.items()):
                entry=tarfile.TarInfo(name)
                entry.mode=0o644
                entry.size=len(body)
                tar.addfile(entry,io.BytesIO(body))
    return encoded.getvalue()


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--repo",type=Path,required=True)
    p.add_argument("--source",required=True)
    p.add_argument("--stage",choices=["test"],required=True)
    p.add_argument("--release-tag",required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    if a.out.name!=AUTH["ASSET"]:
        raise SystemExit("Unexpected TEST capsule asset name")
    if a.out.exists() or a.out.is_symlink():
        raise SystemExit("TEST capsule destination already exists")
    files=checked_policy(a.repo,a.source,a.stage,a.release_tag,os.environ)
    if files is None:
        return
    blob=build(a.repo,a.source,a.stage,files=files)
    with a.out.open("xb") as f:
        f.write(blob)
    AUTH["inspect"](a.out,a.source)


if __name__=="__main__":
    main()
