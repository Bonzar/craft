"""Control-side release handoff using the ordinary already-trusted gh verifier.

Only writes the canonical proof to stdout after real signature and OCI verification.
The release operator supplies the independently approved exact source and release ID;
the host receives the handoff SHA through the same protected caller as Manager pins.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys

HERE=Path(__file__).resolve().parent
AUTH=runpy.run_path(str(HERE/"coolify/bootstrap/manager/manager-test-gate-capsule.py"))
ARCHIVE=runpy.run_path(str(HERE/"verify-manager-release-archive.py"))
REPO="Bonzar/craft"
WORKFLOW=REPO+"/.github/workflows/release-craft-service.yml"
SOURCE_REF="refs/heads/main"
LIVE_CHECK="Check live signed TEST capsule preverification on the release controller"
FIELDS=("id","tag_name","target_commitish","draft","prerelease","immutable","published_at")
ASSETS=("id","name","state","digest","size")
NAMES={AUTH["ARCHIVE"],AUTH["RECEIPT"],AUTH["ASSET"]}


def need(q, why):
    if not q: raise ValueError(why)


def gh(args):
    return subprocess.check_output(["gh",*args],timeout=30,stderr=subprocess.DEVNULL)


def fingerprint(path):
    need(path.resolve(strict=True)==path,"release file is aliased")
    m=path.lstat()
    need(stat.S_ISREG(m.st_mode) and m.st_nlink==1 and 0<m.st_size<2*1024**3,"unexpected candidate file")
    d=sha256()
    ident=lambda m:(m.st_dev,m.st_ino,m.st_size,m.st_mtime_ns,m.st_ctime_ns)
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        need(ident(os.fstat(f.fileno()))==ident(m),"release changed before read")
        while block:=f.read(1<<20):d.update(block)
        need(ident(os.fstat(f.fileno()))==ident(m),"release changed during read")
    need(ident(path.lstat())==ident(m),"release changed at readback")
    return d.hexdigest(),m.st_size


def prepare(root, source, tag, release_id, *, call=gh):
    root=Path(root)
    need(root.is_absolute() and root.resolve(strict=True)==root and root.is_dir(),"expected canonical staging path")
    need(re.fullmatch(r"[a-f0-9]{40}",source) and ARCHIVE["TAG"].fullmatch(tag)
         and type(release_id) is int and release_id>0,"expected separately approved immutable identity")
    data_path=f"repos/{REPO}/releases/tags/{tag}"
    tag_path=f"repos/{REPO}/git/ref/tags/{tag}"
    rel=AUTH["json_bytes"](call(["api",data_path]))
    need((rel.get("id"),rel.get("tag_name"),rel.get("target_commitish"),rel.get("immutable"),rel.get("draft"))
         ==(release_id,tag,source,True,False) and type(rel.get("id")) is int,"outside immutable release identity")
    meta={k:rel[k] for k in FIELDS}
    meta["assets"]=[{k:a[k] for k in ASSETS} for a in rel["assets"]]
    expected={a["name"]:(a["digest"],a["size"]) for a in meta["assets"]}
    need(len(meta["assets"])==3 and set(expected)==NAMES,"unexpected immutable asset list")
    meta["assets"].sort(key=lambda a:a["name"])
    ref=AUTH["json_bytes"](call(["api",tag_path]))
    need(ref.get("ref")=="refs/tags/"+tag,"unexpected release ref")
    obj=ref["object"]
    if obj.get("type")=="tag":
        exact=obj["sha"]
        need(re.fullmatch(r"[a-f0-9]{40}",exact),"unexpected annotated-tag SHA")
        annotated=AUTH["json_bytes"](call(["api",f"repos/{REPO}/git/tags/{exact}"]))
        need(annotated.get("sha")==exact,"annotated tag changed")
        obj=annotated["object"]
    need((obj.get("type"),obj.get("sha"))==("commit",source),"tag does not resolve to expected exact source")
    for name in sorted(NAMES):
        path=root/name
        sha,size=fingerprint(path)
        need(("sha256:"+sha,size)==expected[name],"immutable asset bytes differ")
        call(["attestation","verify",str(path),"--repo",REPO,"--signer-workflow",WORKFLOW,
              "--signer-digest",source,"--source-digest",source,"--source-ref",SOURCE_REF,"--deny-self-hosted-runners"])
        need(fingerprint(path)==(sha,size),"asset changed during cryptographic verification")
    rb=(root/AUTH["RECEIPT"]).read_bytes()
    receipt=AUTH["json_bytes"](rb)
    AUTH["final_assets"](meta,receipt,AUTH["sha"](rb))
    actual=ARCHIVE["verify"](root/AUTH["ARCHIVE"],source,tag,receipt["payload_sha256"],
                             receipt["transfer_sha256"],str(release_id),root/AUTH["ASSET"])
    need(receipt==actual,"signed exact release receipt differs from recomputed archive and capsule")
    for name in sorted(NAMES):
        sha,size=fingerprint(root/name)
        need(("sha256:"+sha,size)==expected[name],"asset changed before handoff")
    return dict(schema="craft.manager-verified-release-handoff/v1",repo=REPO,stage="test",
                source_sha=source,release_tag=tag,release_id=release_id,
                signer=dict(workflow=WORKFLOW,signer_digest=source,source_digest=source,source_ref=SOURCE_REF,runner="github-hosted"),
                immutable_release=meta,tag_target=dict(ref=ref["ref"],type="commit",sha=source),
                capsule_manifest_sha256=receipt["gate_test_capsule"]["manifest_sha256"])


def completed_publisher(source, *, call=gh):
    runs=AUTH["json_bytes"](call(["api",f"repos/{REPO}/actions/workflows/release-please.yml/runs?event=push&head_sha={source}&per_page=20"]))
    candidates=[r for r in runs["workflow_runs"] if r.get("event")=="push" and r.get("head_branch")=="main"
                and r.get("head_sha")==source and type(r.get("run_attempt")) is int and r["run_attempt"]==1
                and (r.get("head_repository") or {}).get("full_name")==REPO and
                (r.get("repository") or {}).get("full_name")==REPO]
    need(len(candidates)==1,"expected one exact native first protected release push")
    run=candidates[0]
    rid=run.get("id")
    need(type(rid) is int and rid>0 and (run.get("status"),run.get("conclusion"))==("completed","success"),
         "exact Manager publication proof has not completed successfully")
    observed=AUTH["json_bytes"](call(["api",f"repos/{REPO}/actions/runs/{rid}/attempts/1/jobs?per_page=100"]))
    jobs=[j for j in observed["jobs"] if j.get("head_sha")==source and j.get("run_id")==rid
          and j.get("run_attempt")==1 and re.fullmatch(r"service \(manager, craft-platform-manager, .+ / finalize_manager_archive",j.get("name",""))]
    need(len(jobs)==1,"expected exact Manager immutable finalizer")
    job=jobs[0]
    jid=job.get("id")
    need(type(jid) is int and jid>0 and (job.get("status"),job.get("conclusion"))==("completed","success"),
         "Manager immutable finalizer did not pass")
    steps=[k for k in job.get("steps",[]) if k.get("name")==LIVE_CHECK]
    need(len(steps)==1 and (steps[0].get("status"),steps[0].get("conclusion"))==("completed","success"),
         "Manager post-seal controller proof was not successful")
    return dict(run_id=rid,job_id=jid,run_attempt=1,source_sha=source,check=LIVE_CHECK)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets")
    parser.add_argument("source")
    parser.add_argument("tag")
    parser.add_argument("release_id",type=int)
    parser.add_argument("--check-only",action="store_true",help="Run release CI verification without issuing a handoff")
    args=parser.parse_args()
    try:
        if args.check_only:
            prepare(args.assets,args.source,args.tag,args.release_id)
            print("Live signed Manager TEST handoff verified on the release controller (no host execution or handoff).")
        else:
            need(re.fullmatch(r"[a-f0-9]{40}",args.source),"expected approved source SHA")
            publisher=completed_publisher(args.source)
            print(json.dumps(prepare(args.assets,args.source,args.tag,args.release_id)|{"publisher":publisher},
                             sort_keys=True,separators=(",",":")))
    except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError):
        print("Protected Manager handoff preparation failed; no proof issued.",file=sys.stderr)
        raise SystemExit(2) from None
