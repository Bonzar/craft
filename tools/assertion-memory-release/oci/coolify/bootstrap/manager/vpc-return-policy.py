"""Host-side Manager VPC migration input and bounded signed legacy recovery."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

YNDX = "198.19.0.0/16"
PEER = "198.19.0.1"
CONTROL = "203.0.113.1"
LEGACY = "craft-platform-manager:craft-platform-manager-v1.9.2"
LEGACY_ID = "sha256:5da1a5dddf40f6779eee82bdf6ea81d5fef63f1d5901fdd1065a50712dcd193d"
STAGES = ("test", "prod")


def require(ok, message="input rejected"):
    if not ok:
        raise ValueError(message)


def restore_legacy_route(ip_call, gateway):
    """Replay only the documented historical prefix, in the already scoped namespace."""
    gw = ipaddress.IPv4Address(gateway)
    require(any(gw in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")),
            "legacy bridge must use a private gateway")

    def route_at(ip):
        rows = json.loads(ip_call("-j", "-4", "route", "get", ip))
        require(type(rows) is list and len(rows) == 1, "unexpected route lookup")
        return rows[0]

    def present():
        return json.loads(ip_call("-j", "-4", "route", "show", "exact", YNDX))

    def expected_route(rows):
        return (type(rows) is list and len(rows) == 1 and rows[0].get("dst") == YNDX
                and rows[0].get("dev") == "eth0" and rows[0].get("gateway") == str(gw))

    require(route_at(str(gw)).get("dev") == "eth0" and not route_at(str(gw)).get("gateway"),
            "legacy bridge gateway is not directly reachable")
    require(route_at(CONTROL).get("dev") == "craftvless", "legacy public egress is not tunnel-only")
    installed = present()
    if installed:
        require(expected_route(installed), "refusing to replace a conflicting VPC route")
    else:
        require(route_at(PEER).get("dev") == "craftvless", "unexpected existing private peer return route")
        # No host route calls, no replace/flush, no new default, and no retries on a concurrent route.
        ip_call("-4", "route", "add", YNDX, "via", str(gw), "dev", "eth0")
    require(expected_route(present()), "historical VPC return route missing")
    peer = route_at(PEER)
    require(peer.get("dev") == "eth0" and peer.get("gateway") == str(gw), "VPC reply is still not direct")
    require(route_at(CONTROL).get("dev") == "craftvless", "public default changed")


def private_file(path):
    require(path.is_absolute() and path.resolve(strict=True) == path, "expected canonical private file")
    m = path.lstat()
    require(stat.S_ISREG(m.st_mode) and m.st_uid == 0 and stat.S_IMODE(m.st_mode) == 0o600,
            "expected root-only private file")
    return path


def admitted_config(path, *, require_route=True):
    doc = json.loads(private_file(path).read_text())
    require(all(type(doc.get(s+"_lane")) is dict for s in STAGES) and type(doc.get("native_gate")) is dict,
            "expected both Manager-owned gateway lanes")
    egress = doc.get("egress")
    require(type(egress) is dict and type(egress.get("vless_outbound")) is dict,
            "expected existing VLESS configuration")
    if require_route:
        require(egress.get("gateway_return_cidrs") == [YNDX], "declare the reviewed Yandex return prefix first")
    return doc


def prepare_config(original, output):
    # A separate file in the same directory preserves existing relative binds and the rollback file.
    obj = admitted_config(original, require_route=False)
    require(output.is_absolute() and output.parent.resolve(strict=True) == original.parent
            and output.parent == original.parent and output != original,
            "candidate config must be a different file in the same protected directory")
    egress = obj["egress"]
    require(egress.get("gateway_return_cidrs") in (None, [], [YNDX]),
            "refusing to overwrite a different route policy")
    egress["gateway_return_cidrs"] = [YNDX]
    contents = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    os.umask(0o077)
    if output.exists():
        require(private_file(output).read_text() == contents, "existing candidate input differs")
    else:
        with output.open("x") as fd:
            fd.write(contents)
    return hashlib.sha256(contents.encode()).hexdigest()


def require_plan(config, plan, expected_sha):
    proposed = admitted_config(config)
    raw = private_file(plan).read_bytes()
    require(re.fullmatch(r"[0-9a-f]{64}", expected_sha) and hashlib.sha256(raw).hexdigest() == expected_sha,
            "approved rollback plan checksum mismatch")
    obj = json.loads(raw)
    p = obj.get("name", "")
    require(type(p) is str and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", p), "invalid Compose project")
    require(set(obj.get("services", {})) == {"manager"}, "rollback must replay only Manager")
    m = obj["services"]["manager"]
    require(m.get("image") == LEGACY and m.get("platform") == "linux/amd64"
            and m.get("pull_policy") == "never" and m.get("privileged") is True
            and not any(k in m for k in ("build", "entrypoint", "command", "network_mode", "pid", "devices")),
            "not the admitted immutable legacy Manager")
    require(set(m.get("networks", {})) == {"default"} and set(obj.get("networks", {})) == {"default"}
            and obj["networks"]["default"] == {"name": p+"_default"},
            "rollback requires the existing private Compose bridge")
    require(m.get("environment") == {"CRAFT_MANAGER_PROD_OPT_IN":"1"}, "unexpected rollback Manager environment")
    ports = m.get("ports", [])
    require({(str(a["target"]), str(a["published"]), a["protocol"]) for a in ports}
            == {("8443","8443","tcp"),("8444","8444","tcp")} and len(ports)==2
            and all(ipaddress.IPv4Address(a["host_ip"]).is_private and a["host_ip"] != "0.0.0.0" for a in ports),
            "rollback must keep both existing private ingress listeners")
    vol = {x["target"]: x for x in m.get("volumes", [])}
    named={"/var/lib/docker":"engine-data","/var/lib/craft-manager":"manager-data"}
    binds={"/run/craft-manager.json": None}
    for stage in STAGES:
        root=config.parent/f"runtime-{stage}"
        bindroot=f"/run/craft-runtime/{stage}"
        binds.update({bindroot+"/base/settings.json": root/"base/settings.json",
                      bindroot+"/base/codex":root/"base/codex",
                      bindroot+"/ingress-tls":root/"ingress-tls"})
    require(set(vol)==set(named)|set(binds) and len(vol)==len(m.get("volumes", [])),
            "rollback mount contract changed")
    for target, name in named.items():
        require(vol[target]["type"]=="volume" and vol[target]["source"]==name
                and obj["volumes"][name]["name"]==p+"_"+name, "rollback persistent volume changed")
    original=private_file(Path(vol["/run/craft-manager.json"]["source"]))
    require(original!=config and original.parent==config.parent, "expected separate original closed input")
    binds["/run/craft-manager.json"]=original
    original_data=json.loads(original.read_text())
    equal_candidate=original_data.copy()
    equal_candidate["native_gate"]=proposed["native_gate"]
    equal_candidate["egress"]={**original_data["egress"], "gateway_return_cidrs":[YNDX]}
    if "hosted_sites_ingress" in proposed["test_lane"]:
        equal_candidate["test_lane"]={**original_data["test_lane"],
            "hosted_sites_ingress":proposed["test_lane"]["hosted_sites_ingress"]}
    require(equal_candidate==proposed,"prospective configuration changes unrelated closed settings")
    for dst, path in binds.items():
        require(vol[dst]["type"]=="bind" and vol[dst]["source"]==str(path) and vol[dst].get("read_only") is True,
                "rollback original configuration/legacy mount changed")
    return p, ports


def quiet(*args, timeout=10):
    return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=timeout)


def recover(config, plan, expected_sha):
    project, ports = require_plan(config, plan, expected_sha)
    require(quiet("docker","image","inspect","--platform","linux/amd64","-f","{{.Id}}",LEGACY).strip()==LEGACY_ID,
            "verified legacy rollback image unavailable locally")
    for volume in ("engine-data", "manager-data"):
        name=project+"_"+volume
        require(quiet("docker","volume","inspect","-f","{{.Name}}",name).strip()==name,
                "existing rollback volume missing; refusing to provision a replacement")
    require(quiet("docker","network","inspect","-f","{{.Driver}}",project+"_default").strip()=="bridge",
            "existing rollback bridge missing")
    prefix=("docker","compose","-p",project,"-f",str(plan))
    # Apply the legacy reply pin before waiting for public health, without re-rendering nginx.
    subprocess.run((*prefix,"up","-d","--no-build","--pull","never","manager"),check=True,timeout=35)
    ids=quiet(*prefix,"ps","--all","-q","manager").split()
    require(len(ids)==1 and re.fullmatch(r"[0-9a-f]{64}",ids[0]), "cannot identify exact rollback container")
    ident=ids[0]
    d=json.loads(quiet("docker","inspect",ident))[0]
    active=(d.get("ImageManifestDescriptor") or {}).get("Digest") or d["Image"]
    require(active==LEGACY_ID and d["HostConfig"]["NetworkMode"]==project+"_default",
            "unexpected active legacy Manager or network mode")
    nets=d["NetworkSettings"]["Networks"]
    require(set(nets)=={project+"_default"}, "unexpected legacy networks")
    def binding_set(runtime):
        return {(k, v["HostIp"], v["HostPort"]) for k, values in runtime.items() for v in values}
    require(binding_set(d["HostConfig"]["PortBindings"])==
            {(str(x["target"])+"/tcp",str(x["host_ip"]),str(x["published"])) for x in ports},
            "rollback private listeners did not match the approved plan")
    gateway=nets[project+"_default"]["Gateway"]
    # Old entrypoint first installs its own tunnel default; do not compete with that initialization.
    until=time.monotonic()+28
    while True:
        try:
            status=json.loads(quiet("docker","exec",ident,"ip","-j","-4","route","get",CONTROL))
            if status and status[0].get("dev")=="craftvless":
                break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
        require(time.monotonic()<until, "legacy tunnel did not start")
        time.sleep(1)
    restore_legacy_route(lambda *v: quiet("docker","exec",ident,*v), gateway)
    print("PASS rollback.vpc-reply historical Manager namespace route; public tunnel preserved",flush=True)
    subprocess.run((*prefix,"up","-d","--no-build","--pull","never","--wait","--wait-timeout","65","manager"),
                   check=True,timeout=77)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=("prepare","preflight","recover"))
    p.add_argument("config",type=Path)
    p.add_argument("target",type=Path)
    p.add_argument("sha",nargs="?")
    a=p.parse_args()
    try:
        if a.action=="prepare":
            require(a.sha is None,"unexpected checksum for config preparation")
            print("prepared private Manager config SHA256",prepare_config(a.config,a.target))
        else:
            require(a.sha is not None,"expected signed rollback plan checksum")
            if a.action=="preflight":
                require_plan(a.config,a.target,a.sha)
                require(quiet("docker","image","inspect","--platform","linux/amd64","-f","{{.Id}}",LEGACY).strip()==LEGACY_ID,
                        "verified legacy rollback image unavailable locally")
                print("PASS preflight.legacy-vpc-rollback")
            else:
                recover(a.config,a.target,a.sha)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        # ValueErrors raised by schema/route validators are static, never print filesystem or subprocess internals.
        msg=str(error) if type(error) is ValueError else type(error).__name__
        print("FAIL vpc-return."+a.action+": "+msg,file=sys.stderr)
        raise SystemExit(1) from None


if __name__=="__main__":
    main()
