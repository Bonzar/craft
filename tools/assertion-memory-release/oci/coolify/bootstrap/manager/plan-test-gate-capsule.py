"""Explicit read-only TEST gate host preflight. This tool cannot apply or recover."""
from pathlib import Path
import json
import os
import re
import runpy
import stat
import subprocess
import sys

HERE=Path(__file__).resolve().parent
AUTH=runpy.run_path(str(HERE.parents[2]/"manager-test-gate-capsule.py"))
SERVICE="craft-codex-base-test.service"
SOCKET="craft-codex-base-test.socket"
UNIT_DIR=Path("/etc/systemd/system")
PENDING=Path("/var/lib/craft-codex-filter/test-activation.pending.json")
OLD_GATE=Path("/opt/craft-codex-filter/gateway.py")
REVISION_ROOT=Path("/opt/craft-codex-filter/test-revisions")
INTERPRETER="/opt/craft-codex-filter/venv/bin/python3"
EXEC=f"ExecStart={INTERPRETER} -I -B "
REF=re.compile(r"[0-9a-f]{40}\Z")
HASH=re.compile(r"[0-9a-f]{64}\Z")
TAG=re.compile(r"craft-platform-manager-v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")

class Guard(ValueError):
    pass

def require(ok, reason):
    if not ok: raise Guard(reason)

def guarded_bytes(path, *, owner=0, modes=(0o644,), limit=262144):
    """Require trusted immutable-to-other-users bytes, never traverse a symlink."""
    path=Path(path)
    require(path.is_absolute() and path.resolve(strict=True)==path,'noncanonical file')
    for directory in path.parents:
        info=directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid==owner
                and not (stat.S_IMODE(info.st_mode)&0o022),'untrusted parent directory')
    info=path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid==owner
            and stat.S_IMODE(info.st_mode) in modes and info.st_nlink==1,'unexpected file identity')
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as stream:
        actual=os.fstat(stream.fileno())
        require(stat.S_ISREG(actual.st_mode) and
                (actual.st_dev,actual.st_ino,actual.st_uid,actual.st_mode,actual.st_nlink)
                ==(info.st_dev,info.st_ino,info.st_uid,info.st_mode,info.st_nlink),
                'file drift during preflight')
        data=stream.read(limit+1)
    require(0<len(data)<=limit,'unexpected file size')
    return data


def run(argv):
    return subprocess.check_output(argv,timeout=15,stderr=subprocess.DEVNULL)


def show(unit):
    keys=("Id","LoadState","FragmentPath","DropInPaths","NeedDaemonReload","ActiveState")
    extra=("ExecStart",) if unit==SERVICE else ("Listen","Triggers")
    raw=run(["systemctl","show","--no-pager",*("--property="+k for k in (*keys,*extra)),unit])
    pairs=[line.split("=",1) for line in raw.decode("ascii").splitlines()]
    require(len(pairs)==len(keys)+len(extra) and all(len(kv)==2 for kv in pairs),'unexpected loaded state')
    fields=dict(pairs)
    require(set(fields)==set((*keys,*extra)),'unexpected loaded state')
    return fields


def pins(data):
    p=AUTH["json_bytes"](data)
    keys={"source","tag","release_id","old_revision","service_sha256","socket_sha256","gate_sha256","front"}
    require(type(p) is dict and set(p)==keys,'invalid pin schema')
    require(type(p["source"]) is str and REF.fullmatch(p["source"]) and
            type(p["tag"]) is str and TAG.fullmatch(p["tag"]) and
            type(p["release_id"]) is int and p["release_id"]>0,'invalid candidate release pin')
    require(p["old_revision"] is None or type(p["old_revision"]) is str and REF.fullmatch(p["old_revision"]),
            'invalid old revision pin')
    require(all(type(p[k]) is str and HASH.fullmatch(p[k]) for k in ("service_sha256","socket_sha256","gate_sha256")),
            'invalid existing checksum pin')
    front=p["front"]
    require(type(front) is str and re.fullmatch(r"/[a-zA-Z0-9_./-]+",front) and str(Path(front))==front
            and ".." not in Path(front).parts and Path(front).parts[-4:]==("runtime-test","base","codex","app-server.sock"),
            'invalid TEST front path')
    return p


def verify_release(root,p):
    receipt_path=root/AUTH["RECEIPT"]
    capsule_path=root/AUTH["ASSET"]
    rb=guarded_bytes(receipt_path, modes=(0o600,0o644),limit=65536)
    cb=guarded_bytes(capsule_path,modes=(0o600,0o644),limit=AUTH["ARCHIVE_LIMIT"])
    for subject in (receipt_path,capsule_path):
        run(["gh","attestation","verify",str(subject),"--repo","Bonzar/craft",
             "--signer-workflow","Bonzar/craft/.github/workflows/release-craft-service.yml",
             "--signer-digest",p["source"],"--source-digest",p["source"],
             "--source-ref","refs/heads/main","--deny-self-hosted-runners"])
    receipt=AUTH["json_bytes"](rb)
    require((receipt.get("repo"),receipt.get("product"),receipt.get("source_sha"),
             receipt.get("release_tag"),receipt.get("draft_release_id"),receipt.get("asset"))
            ==("Bonzar/craft","manager",p["source"],p["tag"],p["release_id"],AUTH["ARCHIVE"]),
            'unexpected signed receipt identity')
    require(AUTH["local"](root,receipt) and AUTH["sha"](cb)==receipt["gate_test_capsule"]["transfer_sha256"],
            'wrong verified capsule')
    # Check artifact bytes again after attestation and immutable metadata verification.
    rel=AUTH["json_bytes"](run(["gh","api","repos/Bonzar/craft/releases/tags/"+p["tag"]]))
    AUTH["final_assets"](rel,receipt,AUTH["sha"](rb))
    ref=AUTH["json_bytes"](run(["gh","api","repos/Bonzar/craft/git/ref/tags/"+p["tag"]]))
    require(ref.get("ref")=="refs/tags/"+p["tag"],'unexpected release tag')
    obj=ref["object"]
    if obj.get("type")=="tag":
        annotated=obj.get("sha")
        require(type(annotated) is str and REF.fullmatch(annotated),'invalid annotated tag')
        tag=AUTH["json_bytes"](run(["gh","api","repos/Bonzar/craft/git/tags/"+annotated]))
        require(tag.get("sha")==annotated,'annotated tag drifted')
        obj=tag["object"]
    require((obj.get("type"),obj.get("sha"))==("commit",p["source"]),'tag source drifted')
    require(guarded_bytes(receipt_path,modes=(0o600,0o644),limit=65536)==rb and
            guarded_bytes(capsule_path,modes=(0o600,0o644),limit=AUTH["ARCHIVE_LIMIT"])==cb,
            'release files changed during attestation')


def _one(lines,prefix):
    matched=[x[len(prefix):] for x in lines if x.startswith(prefix)]
    require(len(matched)==1,'ambiguous unit identity')
    return matched[0]


def front_socket(path):
    path=Path(path)
    require(path.resolve(strict=True)==path,'noncanonical TEST socket')
    info=path.lstat()
    parent=path.parent.lstat()
    require(stat.S_ISSOCK(info.st_mode) and (info.st_uid,info.st_gid,stat.S_IMODE(info.st_mode))==(10000,10000,0o600)
            and stat.S_ISDIR(parent.st_mode)
            and (parent.st_uid,parent.st_gid,stat.S_IMODE(parent.st_mode))==(10000,10000,0o700),
            'TEST front socket identity drifted')


def check_installed(p, *, read=guarded_bytes, loaded=show, marker=os.path.lexists, socket_witness=front_socket):
    require(not marker(PENDING),'pending activation requires recovery-only operator path')
    paths=[UNIT_DIR/SERVICE,UNIT_DIR/SOCKET]
    prior=OLD_GATE if p["old_revision"] is None else REVISION_ROOT/p["old_revision"]/"gateway.py"
    service,socket,old=[read(path) for path in (*paths,prior)]
    require(tuple(map(AUTH["sha"],(service,socket,old)))==
            tuple(p[k] for k in ("service_sha256","socket_sha256","gate_sha256")),'on-disk TEST state drifted')
    exec_value=_one(service.decode("ascii").splitlines(),"ExecStart=")
    wanted=f"{EXEC.removeprefix('ExecStart=')}{prior} --socket-activation --listen {p['front']} "
    require(exec_value.startswith(wanted) and re.fullmatch(r"[a-zA-Z0-9_./ -]+",exec_value),'unexpected TEST launcher')
    require(_one(socket.decode("ascii").splitlines(),"ListenStream=")==p["front"] and
            _one(socket.decode("ascii").splitlines(),"Service=")==SERVICE,'unexpected TEST socket unit')
    for unit,path in zip((SERVICE,SOCKET),paths):
        fields=loaded(unit)
        require(tuple(fields.get(k) for k in ("Id","LoadState","FragmentPath","DropInPaths","NeedDaemonReload","ActiveState"))
                ==(unit,"loaded",str(path),"","no","active"),'loaded TEST unit drifted')
        if unit==SERVICE:
            args=fields.get("ExecStart","")
            require(args.startswith("{ path="+INTERPRETER+" ; argv[]="+exec_value+" ; ")
                    and args.count("argv[]=")==1,'loaded TEST launcher drifted')
        else:
            require(fields.get("Listen")==p["front"]+" (Stream)" and fields.get("Triggers")==SERVICE,
                    'loaded TEST socket drifted')
    socket_witness(p['front'])
    require(not marker(PENDING),'pending activation appeared during preflight')


def plan(pin_file, asset_dir):
    p=pins(guarded_bytes(pin_file,modes=(0o600,),limit=4096))
    verify_release(Path(asset_dir),p)
    check_installed(p)
    # No authoritative drain/admission token exists for the running gate.
    # Do not infer a race-free idle window from process, SQLite or socket snapshots.
    return {"candidate":"verified","installed":"unchanged","activation":"blocked_no_authoritative_test_session_drain"}


def main():
    try:
        if len(sys.argv)!=3:raise Guard('invalid preflight invocation')
        print(json.dumps(plan(*sys.argv[1:]),sort_keys=True))
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,subprocess.SubprocessError):
        print(json.dumps({"candidate":"unconfirmed","activation":"blocked_preflight"}),file=sys.stderr)
        return 2
    return 20  # A verified plan is still not authorization or readiness to activate.

if __name__=="__main__":raise SystemExit(main())
