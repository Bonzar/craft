"""Deterministic TEST-only companion for the existing signed Manager release."""
import argparse
import gzip
import io
import json
from pathlib import Path
import re
import runpy
import subprocess
import tarfile

AUTH = runpy.run_path(str(Path(__file__).with_name("manager-test-gate-capsule.py")))
PREFIX = "tools/assertion-memory-release/native-codex-gate/"


def _git(repo,*args):
    return subprocess.check_output(
        ["git","--no-replace-objects","-C",str(repo),*args],stderr=subprocess.DEVNULL,timeout=10)


def _regular_blob(repo, source, name):
    path = PREFIX+name
    entry = _git(repo,"ls-tree","-z",source,"--",path)
    fields = entry.split(b"\0")
    if len(fields) != 2 or fields[1] or b"\t" not in fields[0]:
        raise ValueError("Missing exact TEST capsule source file")
    metadata, found = fields[0].split(b"\t",1)
    mode, kind, blob = metadata.split()
    if mode!=b"100644" or kind!=b"blob" or found!=path.encode():
        raise ValueError("Unexpected TEST capsule source file type")
    pin=blob.decode("ascii")
    size=int(_git(repo,"cat-file","-s",pin))
    if not 0 < size <= AUTH["FILE_LIMITS"][name]:
        raise ValueError("Unexpected TEST capsule source size")
    data=_git(repo,"cat-file","blob",pin)
    if len(data)!=size:
        raise ValueError("TEST capsule source size changed")
    return data


def build(repo, source, stage):
    if stage!="test" or not re.fullmatch(r"[0-9a-f]{40}",source):
        raise ValueError("TEST capsule requires an exact protected source and stage")
    if _git(repo,"rev-parse","--verify","HEAD^{commit}").strip()!=source.encode():
        raise ValueError("TEST capsule source does not match checked-out release commit")
    files={name:_regular_blob(repo,source,name) for name in ("gateway.py","render_systemd.py","requirements.txt")}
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
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    if a.out.name!=AUTH["ASSET"]:
        raise SystemExit("Unexpected TEST capsule asset name")
    blob=build(a.repo,a.source,a.stage)
    with a.out.open("xb") as f:
        f.write(blob)
    AUTH["inspect"](a.out,a.source)


if __name__=="__main__":
    main()
