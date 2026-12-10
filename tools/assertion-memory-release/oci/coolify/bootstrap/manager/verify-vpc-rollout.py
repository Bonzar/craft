"""Named, sanitized checks for the explicitly approved shared Manager rollout."""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
STAGES = ("test", "prod")
PORTS = {"test": 8443, "prod": 8444}
APPS = [f"craft-{app}-{stage}-{app}-1" for stage in STAGES for app in ("base","visual")]
CHECKS = (("/visual", 200), ("/api/v1/health", 200), ("/api/v1/graph", 401))
POLICY = runpy.run_path(str(ROOT / "vpc-return-policy.py"))
NATIVE = r"""
import json, os, stat
from websockets.sync.client import unix_connect
from websockets.exceptions import ConnectionClosedError
p="/run/craft-base-model/app-server.sock"
s=os.stat(p)
assert os.geteuid()==10000 and not os.path.exists("/run/craft-native-provider")
assert stat.S_ISSOCK(s.st_mode) and (s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode))==(10000,10000,0o600)
with unix_connect(p,uri="ws://localhost",open_timeout=4,close_timeout=1,proxy=None) as ws:
    ws.send(json.dumps({"jsonrpc":"2.0","id":1,"method":"initialize","params":{
        "clientInfo":{"name":"craft-base","version":"1"},"capabilities":{"experimentalApi":True}}}))
    answer=json.loads(ws.recv(timeout=5))
    assert answer.get("id")==1 and "error" not in answer and answer["result"]["userAgent"].startswith("codex/")
    ws.send(json.dumps({"jsonrpc":"2.0","method":"initialized","params":{}}))
    ws.send(json.dumps({"jsonrpc":"2.0","id":2,"method":"getAuthStatus","params":{"includeToken":False}}))
    try:
        ws.recv(timeout=5)
    except ConnectionClosedError as err:
        assert err.rcvd is not None and err.rcvd.code==1008
    else:
        raise RuntimeError("expected closed socket for denied method")
"""
LOCAL = r"""
import re, subprocess, sys
from pathlib import Path
stage,port,path=sys.argv[1:]
assert stage in ("test","prod") and port in ("8443","8444")
assert path in ("/visual","/api/v1/health","/api/v1/graph")
root=Path(f"/run/craft-runtime/{stage}/ingress-tls")
key=(root/"gateway-key").read_text().strip()
host=(root/"gateway-origin-host").read_text().strip()
assert re.fullmatch(r"[a-f0-9]{64}",key) and re.fullmatch(r"[A-Za-z0-9.-]{1,253}",host)
options=(f'url = "https://{host}:{port}{path}"\nresolve = "{host}:{port}:127.0.0.1"\n'
         f'header = "X-Craft-Gateway-Proof: {key}"\ncacert = "{root}/chain.pem"\n')
p=subprocess.run(["curl","--config","-","--noproxy","*","--silent","--max-time","6",
                  "--output","/dev/null","--write-out","%{http_code}"],input=options,
                 text=True,capture_output=True,timeout=7)
if p.returncode:
    raise SystemExit(p.returncode)
print(p.stdout)
"""


class Failure(Exception):
    def __init__(self, step, reason):
        self.step, self.reason = step, reason


def command(step, *args, timeout=11):
    try:
        result = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Failure(step,"deadline") from None
    except OSError:
        raise Failure(step,"execution") from None
    if result.returncode:
        raise Failure(step,f"subprocess exit={result.returncode}")
    return result.stdout.strip()


def equal(step, condition):
    if not condition:
        raise Failure(step,"unexpected state")


def safe_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def app_state(inner):
    rows=json.loads(command("apps.inspect",*inner,"inspect",*APPS,"craft-portainer"))
    data={}
    for c in rows:
        name=c["Name"].lstrip("/")
        state=c["State"]
        equal("apps."+name+".running",state["Running"])
        if name in APPS:
            equal("apps."+name+".health",state["Health"]["Status"]=="healthy")
        data[name]=dict(id=c["Id"], image=c["Image"], mounts=sorted(
            [m["Type"],m.get("Name",""),m["Source"],m["Destination"],m["RW"]] for m in c["Mounts"]))
    equal("apps.inventory",set(data)==set(APPS)|{"craft-portainer"})
    return data


def witness(config, phase, project):
    spec=POLICY["admitted_config"](config)
    before_dir=config.parent
    n=project+"-manager-1"
    dock=("docker","exec",n)
    inner=(*dock,"docker","--host=unix:///run/craft-engine/docker.sock")
    row=json.loads(command("manager.inspect","docker","inspect",n))[0]
    platform=(row.get("ImageManifestDescriptor") or {}).get("Digest") or row["Image"]
    expected=POLICY["LEGACY_ID"] if phase=="legacy" else os.environ.get("CRAFT_MANAGER_PREBUILT_ID")
    equal("manager.signed-image",expected is not None and platform==expected)
    equal("manager.health",row["State"]["Health"]["Status"]=="healthy")
    volumes=sorted([m["Destination"],m["Name"]] for m in row["Mounts"] if m["Type"]=="volume")
    ports=row["HostConfig"]["PortBindings"]
    mounts={m["Destination"]:m for m in row["Mounts"]}
    bridge=row["NetworkSettings"]["Networks"].get(project+"_default",{})
    equal("manager.private-bridge",bool(bridge.get("Gateway")) and len(row["NetworkSettings"]["Networks"])==1)
    if phase=="candidate":
        equal("manager.private-provider",
              "/run/craft-native-provider" in mounts and not mounts["/run/craft-native-provider"]["RW"])
    else:
        equal("manager.legacy-provider-scope","/run/craft-native-provider" not in mounts)
    for stage in STAGES:
        m=mounts.get(f"/run/craft-runtime/{stage}/base/codex",{})
        name="manager-codex" if phase=="candidate" else "codex"
        equal(f"manager.{stage}.front-bind",
              m.get("Source")==str(before_dir/f"runtime-{stage}"/"base"/name)
              and m.get("RW")==(phase=="candidate"))
    route=json.loads(command("vpc.reply-route",*dock,"ip","-j","-4","route","show","exact",POLICY["YNDX"]))
    equal("vpc.reply-route",len(route)==1 and route[0].get("gateway")==bridge["Gateway"]
          and route[0].get("dev")=="eth0")
    ctrl=json.loads(command("vpc.public-egress",*dock,"ip","-j","-4","route","get",POLICY["CONTROL"]))
    equal("vpc.public-egress",len(ctrl)==1 and ctrl[0].get("dev")=="craftvless")
    data=dict(apps=app_state(inner),volumes=volumes,ports=ports,
              ingress={s:safe_sha(before_dir/f"runtime-{s}"/"ingress-tls"/"nginx.conf") for s in STAGES})
    return spec,dock,inner,data


def lane_checks(spec,dock,inner,stage):
    def native():
        command(f"native.{stage}.initialize-and-deny", *inner, "exec", "-u", "10000",
                f"craft-base-{stage}-base-1", "python3", "-I", "-B", "-c", NATIVE, timeout=12)
        return f"PASS native.{stage}.initialize-and-deny (no model turn)"
    host=spec[f"{stage}_lane"]["https_hostname"]
    equal(f"public.{stage}.hostname",type(host) is str and re.fullmatch(r"[A-Za-z0-9.-]{1,253}",host))
    def probe(kind,path,code):
        step=f"{kind}.{stage}.{path.rsplit('/',1)[-1]}"
        if kind=="ingress":
            got=command(step,*dock,"python3","-I","-B","-c",LOCAL,stage,str(PORTS[stage]),path)
        else:
            got=command(step,*dock,"curl","--proto","=https","--silent","--max-time","7",
                        "--output","/dev/null","--write-out","%{http_code}",f"https://{host}{path}")
        if got!=str(code):
            raise Failure(step,f"HTTP {got if re.fullmatch('[0-9]{3}',got) else 'invalid'} (expected {code})")
        return f"PASS {step} HTTP {code}"
    return [(native,())]+[(probe,(k,path,c)) for k in ("ingress","public") for path,c in CHECKS]


def run_qualification(config, phase, project, snapshot, write):
    equal("manager.compose-project",re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}",project) is not None)
    stop=time.monotonic()+(0 if write else 18)
    while True:
        try:
            spec,dock,inner,state=witness(config,phase,project)
            break
        except Failure as e:
            warming = e.step == "manager.health" or (e.step.startswith("apps.") and e.step.endswith(".health"))
            if not warming or time.monotonic() >= stop:
                raise
            time.sleep(1)
    if not write:
        prior=json.loads(POLICY["private_file"](snapshot).read_text())
        equal("identity.original-apps-ports-volumes-ingress",prior==state)
    failures=[]
    with concurrent.futures.ThreadPoolExecutor(max_workers=14) as pool:
        futs=[pool.submit(f,*args) for s in STAGES for f,args in lane_checks(spec,dock,inner,s)]
        for f in concurrent.futures.as_completed(futs):
            try:
                print(f.result(),flush=True)
            except Failure as error:
                print(f"FAIL {error.step}: {error.reason}",file=sys.stderr,flush=True)
                failures.append(error)
    if failures:
        raise Failure("qualification","one or more named checks failed")
    if write:
        os.umask(0o077)
        with snapshot.open("x") as f:
            f.write(json.dumps(state,sort_keys=True)+"\n")
    print("PASS identity.original-apps-ports-volumes-ingress",flush=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("phase",choices=("legacy","candidate"))
    p.add_argument("config",type=Path)
    p.add_argument("project")
    p.add_argument("snapshot",type=Path)
    p.add_argument("--record",action="store_true")
    a=p.parse_args()
    try:
        run_qualification(a.config,a.phase,a.project,a.snapshot,a.record)
    except Failure as error:
        print(f"FAIL {error.step}: {error.reason}",file=sys.stderr,flush=True)
        raise SystemExit(1) from None
    except (ValueError, KeyError, TypeError, OSError):
        print("FAIL qualification.inputs: rejected or unreadable",file=sys.stderr,flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
