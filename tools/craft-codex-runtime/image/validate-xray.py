"""Accept only a single HTTP->VLESS route with a default blackhole."""
import json
import re
import sys

def valid(c):
    if set(c) != {"log","inbounds","outbounds","routing"} or c["log"] != {"loglevel":"none"}:
        return False
    if c["inbounds"] != [{"tag":"codex","listen":"172.31.249.2","port":18483,"protocol":"http","settings":{}}]:
        return False
    deny, relay = c["outbounds"]
    if deny != {"tag":"deny","protocol":"blackhole"} or set(relay) != {"tag","protocol","settings","streamSettings"}:
        return False
    if relay["tag"] != "germany" or relay["protocol"] != "vless":
        return False
    stream = relay["streamSettings"]
    if set(stream) != {"network","security","realitySettings"} or stream["network"] != "tcp" or stream["security"] != "reality":
        return False
    reality = stream["realitySettings"]
    if set(reality) - {"fingerprint","serverName","publicKey","shortId","spiderX"}:
        return False
    [peer] = relay["settings"]["vnext"]
    [user] = peer["users"]
    if set(relay["settings"]) != {"vnext"} or set(peer) != {"address","port","users"}:
        return False
    if peer["port"] != 443 or not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",peer["address"]):
        return False
    if set(user) != {"id","encryption","flow"} or user["encryption"] != "none" or user["flow"] != "xtls-rprx-vision":
        return False
    route = c["routing"]
    [rule] = route["rules"]
    domains = rule["domain"]
    allowed={"full:chatgpt.com","full:auth.openai.com","full:www.cloudflare.com"}
    return (route == {"domainStrategy":"AsIs","rules":[rule]} and
            rule == {"type":"field","inboundTag":["codex"],"domain":domains,"port":"443","outboundTag":"germany"}
            and bool(domains) and len(domains)==len(set(domains)) and set(domains)<=allowed)

if __name__=="__main__":
    try:
        with open(sys.argv[1],encoding="utf-8") as f:
            ok=valid(json.load(f))
    except (OSError,ValueError,TypeError,KeyError,IndexError):
        ok=False
    if not ok:
        sys.exit("Xray configuration rejected")
