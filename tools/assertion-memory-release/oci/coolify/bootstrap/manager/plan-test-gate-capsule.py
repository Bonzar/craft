"""Explicit read-only TEST gate host preflight. This tool cannot apply or recover."""
from pathlib import Path
from hashlib import sha256
import json
import os
import re
import runpy
import stat
import subprocess
import sys

HERE=Path(__file__).resolve().parent
AUTH=runpy.run_path(str(HERE/"manager-test-gate-capsule.py"))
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


def verified_handoff_args():
    path=os.environ.get("CRAFT_TEST_GATE_VERIFIED_HANDOFF_FILE")
    pin=os.environ.get("CRAFT_TEST_GATE_VERIFIED_HANDOFF_SHA256")
    if path is None and pin is None:
        return None
    require(type(path) is str and Path(path).is_absolute() and type(pin) is str and HASH.fullmatch(pin),
            "operator handoff requires separate exact root-file and SHA")
    return Path(path),pin


def _digest_archive(path, size):
    require(path.is_absolute() and path.resolve(strict=True)==path,"untrusted archive path")
    for directory in path.parents:
        m=directory.lstat()
        require(stat.S_ISDIR(m.st_mode) and m.st_uid==0 and not (stat.S_IMODE(m.st_mode)&0o022),
                "untrusted archive parent")
    intro=path.lstat()
    require(stat.S_ISREG(intro.st_mode) and intro.st_uid==0 and intro.st_nlink==1
            and stat.S_IMODE(intro.st_mode) in (0o600,0o644)
            and type(size) is int and 0<size<2*1024**3 and intro.st_size==size,
            "unexpected archive identity or size")
    signature=lambda m:(m.st_dev,m.st_ino,m.st_mode,m.st_uid,m.st_nlink,m.st_size,m.st_mtime_ns,m.st_ctime_ns)
    digest=sha256()
    total=0
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as stream:
        require(signature(os.fstat(stream.fileno()))==signature(intro),"archive exchanged before rehash")
        while block:=stream.read(1<<20):
            digest.update(block)
            total+=len(block)
            require(total<=size,"archive grew during verification")
        require(total==size and signature(os.fstat(stream.fileno()))==signature(intro),"archive changed during rehash")
    require(signature(path.lstat())==signature(intro),"archive changed during verification")
    return digest.hexdigest()


def _preverified_release(root,p,proof):
    handoff_path,wanted=proof
    # A candidate cannot bring its own operator handoff inside its asset tree.
    require(HASH.fullmatch(wanted) and root.resolve(strict=True)==root
            and handoff_path!=root and root not in handoff_path.parents,
            "operator proof must be separate from candidate storage")
    handoff_data=guarded_bytes(handoff_path,modes=(0o600,),limit=16384)
    require(AUTH["sha"](handoff_data)==wanted,"operator handoff SHA mismatch")
    h=AUTH["json_bytes"](handoff_data)
    required={"schema","repo","stage","source_sha","release_tag","release_id","signer",
              "immutable_release","tag_target","capsule_manifest_sha256","publisher"}
    require(isinstance(h,dict) and set(h)==required
            and (h["schema"],h["repo"],h["stage"],h["source_sha"],h["release_tag"],h["release_id"])
            == ("craft.manager-verified-release-handoff/v1","Bonzar/craft","test",p["source"],p["tag"],p["release_id"])
            and type(h["release_id"]) is int,"unexpected operator handoff identity")
    require(h["signer"]==dict(workflow="Bonzar/craft/.github/workflows/release-craft-service.yml",
                    signer_digest=p["source"],source_digest=p["source"],source_ref="refs/heads/main",runner="github-hosted")
            and h["tag_target"]==dict(ref="refs/tags/"+p["tag"],type="commit",sha=p["source"]),
            "unexpected verified signer or tag proof")
    pub=h["publisher"]
    require(isinstance(pub,dict) and set(pub)=={"run_id","job_id","run_attempt","source_sha","check"}
            and all(type(pub[k]) is int and pub[k]>0 for k in ("run_id","job_id","run_attempt"))
            and (pub["run_attempt"],pub["source_sha"],pub["check"])==
                (1,p["source"],"Check live signed TEST capsule preverification on the release controller"),
            "missing protected successful Manager publisher witness")
    rel=h["immutable_release"]
    expected={"id","tag_name","target_commitish","draft","prerelease","immutable","published_at","assets"}
    require(isinstance(rel,dict) and set(rel)==expected and isinstance(rel["assets"],list) and
            all(isinstance(x,dict) and set(x)=={"id","name","state","digest","size"} for x in rel["assets"]),
            "invalid canonical immutable release metadata")
    receipt_path=root/AUTH["RECEIPT"]
    capsule_path=root/AUTH["ASSET"]
    rb=guarded_bytes(receipt_path,modes=(0o600,0o644),limit=65536)
    cb=guarded_bytes(capsule_path,modes=(0o600,0o644),limit=AUTH["ARCHIVE_LIMIT"])
    facts={x["name"]:(x["digest"],x["size"]) for x in rel["assets"]}
    require(len(rel["assets"])==3 and set(facts)=={AUTH["ARCHIVE"],AUTH["RECEIPT"],AUTH["ASSET"]},
            "unexpected canonical Manager asset identity")
    require(all(type(facts[name][1]) is int and facts[name]==("sha256:"+AUTH["sha"](data),len(data))
                for name,data in ((AUTH["RECEIPT"],rb),(AUTH["ASSET"],cb))),
            "receipt or capsule changed against protected operator proof")
    receipt=AUTH["json_bytes"](rb)
    require((receipt.get("repo"),receipt.get("product"),receipt.get("source_sha"),receipt.get("release_tag"),
             receipt.get("draft_release_id"),receipt.get("platform"),receipt.get("asset"),receipt.get("schema_version"),
             receipt.get("image_tag"))
            ==("Bonzar/craft","manager",p["source"],p["tag"],p["release_id"],"linux/amd64",AUTH["ARCHIVE"],
               1,"craft-platform-manager:"+p["tag"])
            and type(receipt["schema_version"]) is int,"unexpected verified Manager receipt")
    cap=AUTH["inspect_bytes"](cb,p["source"])
    require(cap==receipt["gate_test_capsule"] and cap["manifest_sha256"]==h["capsule_manifest_sha256"],
            "mismatched signed TEST capsule manifest")
    AUTH["final_assets"](rel,receipt,AUTH["sha"](rb))
    require(_digest_archive(root/AUTH["ARCHIVE"],facts[AUTH["ARCHIVE"]][1])==receipt["transfer_sha256"],
            "verified Manager archive does not match pinned asset inventory")
    require(guarded_bytes(handoff_path,modes=(0o600,),limit=16384)==handoff_data
            and guarded_bytes(receipt_path,modes=(0o600,0o644),limit=65536)==rb
            and guarded_bytes(capsule_path,modes=(0o600,0o644),limit=AUTH["ARCHIVE_LIMIT"])==cb,
            "release or handoff bytes changed during verification")
    return rb,cb


def verify_release(root,p,*,handoff=None):
    if handoff is not None:
        return _preverified_release(root,p,handoff)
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
    return rb,cb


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
    proof=verified_handoff_args()
    if proof is None:
        verify_release(Path(asset_dir),p)
    else:
        verify_release(Path(asset_dir),p,handoff=proof)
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
