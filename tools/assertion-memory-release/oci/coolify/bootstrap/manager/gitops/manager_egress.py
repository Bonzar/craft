"""Set up outbound routing only in the Compose manager's private namespace."""
import ipaddress
import json
import pathlib
import signal
import socket
import subprocess
import sys
import time

READY = pathlib.Path("/run/craft-engine/egress.ready")
DEVICE = "craftvless"
MANAGER_NS = pathlib.Path("/proc/self/ns/net")
# Only explicit non-public ingress return networks can bypass the tunnel.
# 198.19/16 is the API Gateway VPC source range documented by Yandex.
PRIVATE_GATEWAYS = tuple(map(ipaddress.IPv4Network, (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "198.19.0.0/16",
)))

def ip(family, *args):
    return subprocess.check_output(["ip", family, *args], stderr=subprocess.DEVNULL)

def routes(family, *args):
    return json.loads(ip(family, "-j", "route", *args))

def single_outbound(egress):
    if not isinstance(egress, dict) or not {"vless_outbound"} <= set(egress) <= {"vless_outbound", "gateway_return_cidrs"}:
        raise ValueError("manager egress schema")
    outer = egress["vless_outbound"]
    if (not isinstance(outer, dict) or outer.get("protocol") != "vless"
            or set(outer) - {"protocol", "settings", "streamSettings", "tag"}):
        raise ValueError("manager egress needs one VLESS outbound")
    servers = outer.get("settings", {}).get("vnext", [])
    if not isinstance(servers, list) or len(servers) != 1 or not isinstance(servers[0], dict):
        raise ValueError("manager egress needs one VLESS endpoint")
    retry_address, port = servers[0].get("address"), servers[0].get("port")
    if (not isinstance(retry_address,str) or not retry_address or len(retry_address)>253
            or type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("invalid VLESS endpoint")
    return outer, servers[0], retry_address, port

def gateway_return_networks(egress):
    values = egress.get("gateway_return_cidrs", [])
    if type(values) is not list or len(values) > 8:
        raise ValueError("manager gateway return CIDR list")
    result = []
    for value in values:
        if type(value) is not str or len(value) > 32:
            raise ValueError("invalid manager gateway return CIDR")
        network = ipaddress.IPv4Network(value, strict=True)
        if (str(network) != value or network.prefixlen < 16
                or not any(network.subnet_of(approved) for approved in PRIVATE_GATEWAYS)
                or any(network.overlaps(prior) for prior in result)):
            raise ValueError("unsafe or overlapping manager gateway return CIDR")
        result.append(network)
    return tuple(result)


def pin_gateway_return(networks, gateway):
    for network in networks:
        probe = str(network.network_address + (1 if network.num_addresses > 1 else 0))
        before = routes("-4", "get", probe)[0]
        if before.get("dev") != "eth0" or before.get("gateway") != gateway:
            raise ValueError("return network would overlap a directly connected Docker route")
    for network in networks:
        ip("-4", "route", "replace", str(network), "via", gateway, "dev", "eth0")


def pin(endpoint, family):
    before = routes(family, "get", str(endpoint))[0]
    if before.get("dev") in (None, "lo", DEVICE):
        raise ValueError("unsafe upstream route")
    if "gateway" in before:
        mask = "32" if family == "-4" else "128"
        ip(family, "route", "replace", f"{endpoint}/{mask}", "via", before["gateway"], "dev", before["dev"])
    return before["dev"]

def remove_defaults(family):
    for route in routes(family, "show", "default"):
        argv = ["route", "del", "default"]
        if route.get("gateway"):
            argv.extend(["via", route["gateway"]])
        if route.get("dev"):
            argv.extend(["dev", route["dev"]])
        ip(family, *argv)

def stop(*_):
    raise SystemExit(0)

def main():
    cfg = json.loads(pathlib.Path("/run/craft-manager.json").read_text())
    outbound, endpoint, address, port = single_outbound(cfg["egress"])
    return_networks = gateway_return_networks(cfg["egress"])
    # Compose uses a private bridge with separate PID/network namespaces.
    # Never touch live host networking in a host-network or host-PID invocation.
    if pathlib.Path("/proc/1/comm").read_text().strip() not in ("docker-init", "tini", "craft-manager"):
        raise ValueError("unexpected manager init")
    if not MANAGER_NS.is_symlink() or not pathlib.Path("/.dockerenv").exists():
        raise ValueError("not a Docker manager")
    link = json.loads(subprocess.check_output(["ip","-d","-j","link","show","dev","eth0"]))
    if len(link)!=1 or link[0].get("linkinfo",{}).get("info_kind")!="veth":
        raise ValueError("not a manager veth")
    defaults = routes("-4", "show", "default")
    if len(defaults) != 1 or defaults[0].get("dev") != "eth0":
        raise ValueError("manager bridge default not unique")
    if routes("-4", "get", defaults[0]["gateway"])[0].get("gateway"):
        raise ValueError("manager gateway not locally connected")
    peer = ipaddress.IPv4Address(socket.getaddrinfo(address, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0])
    if not peer.is_global:
        raise ValueError("manager VLESS endpoint must be public IPv4")
    pinned = [(str(peer),"-4",pin(peer,"-4"))]
    if pinned[0][2] != "eth0":
        raise ValueError("VLESS transport must leave via manager bridge")
    if address != str(peer):
        tls = outbound.get("streamSettings", {})
        if tls.get("security") == "tls":
            tls.setdefault("tlsSettings",{}).setdefault("serverName",address)
        endpoint["address"] = str(peer)
    for server in sys.argv[1:]:
        addr = ipaddress.ip_address(server)
        fam = "-4" if addr.version == 4 else "-6"
        pinned.append((server,fam,pin(addr,fam)))
    pin_gateway_return(return_networks, defaults[0]["gateway"])
    ready=READY
    remove_defaults("-6")
    remove_defaults("-4")
    outbound["tag"] = "manager-vless"
    xray_cfg = {"log":{"loglevel":"none"},
        "inbounds":[{"protocol":"tun", "settings":{"name":DEVICE,"mtu":1400,
                    "gateway":["10.254.253.1/30","fd00:dead:beef::1/64"]}}],
        "outbounds":[outbound]}
    p = subprocess.Popen(["/usr/local/bin/craft-manager-xray","run","-c","stdin:"],
        stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        p.stdin.write(json.dumps(xray_cfg).encode())
        p.stdin.close()
        for _ in range(32):
            if p.poll() is not None:
                raise ValueError("manager tunnel startup failed")
            if subprocess.run(["ip","link","show","dev",DEVICE],capture_output=True).returncode==0:
                break
            time.sleep(.25)
        else:
            raise ValueError("manager tunnel interface unavailable")
        for fam, dest in (("-4","198.18.0.1"),("-6","2001:4860:4860::8888")):
            ip(fam,"route","replace","default","dev",DEVICE)
            if routes(fam,"get",dest)[0].get("dev") != DEVICE:
                raise ValueError("manager public route not tunneled")
        for dest, fam, dev in pinned:
            if routes(fam,"get",dest)[0].get("dev") != dev:
                raise ValueError("manager upstream route changed")
        for network in return_networks:
            probe = str(network.network_address + (1 if network.num_addresses > 1 else 0))
            if routes("-4", "get", probe)[0].get("dev") != "eth0":
                raise ValueError("manager gateway return route has changed")
        ready.write_text("ready\n")
        raise SystemExit(1 if p.wait()!=0 else 0)
    finally:
        ready.unlink(missing_ok=True)
        if p.poll() is None:
            p.terminate()
            try: p.wait(4)
            except subprocess.TimeoutExpired: p.kill();p.wait()

if __name__=="__main__":
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    try: main()
    except (ValueError,KeyError,TypeError,AttributeError,OSError,subprocess.SubprocessError):
        print("Manager VLESS cannot start safely",file=sys.stderr)
        raise SystemExit(1)
