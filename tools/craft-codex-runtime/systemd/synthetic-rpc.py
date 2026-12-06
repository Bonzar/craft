import base64, json, os, socket, struct, sys
from pathlib import Path
mode=sys.argv[1]
work=sys.argv[2]
sock=work+"/app.sock"
wire=socket.socket(socket.AF_UNIX)
wire.settimeout(12 if mode!="model" else 40)
wire.connect(sock)
stream=wire.makefile("rb")
key=base64.b64encode(os.urandom(16)).decode()
wire.sendall(f"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
if b" 101 " not in stream.readline():
    raise SystemExit("Unix WebSocket upgrade failed")
while stream.readline() not in (b"\r\n",b""):
    pass
def frame(payload, opcode=1):
    mask=os.urandom(4)
    n=len(payload)
    size=bytes([128+n]) if n<126 else bytes([254])+struct.pack("!H",n)
    wire.sendall(bytes([128+opcode])+size+mask+bytes(b^mask[i%4] for i,b in enumerate(payload)))
def messages():
    while head:=stream.read(2):
        first,second=head
        n=second&127
        if n in (126,127):
            n=int.from_bytes(stream.read(2 if n==126 else 8),"big")
        if n>2**22:
            raise SystemExit("oversized message")
        assert not second&128
        payload=stream.read(n)
        opcode=first&15
        if opcode==8:
            return
        if opcode==9:
            frame(payload,10)
        if opcode==1:
            assert first&128
            yield payload
def send(method,params=None,mid=None):
    req={"method":method}
    if params is not None: req["params"]=params
    if mid is not None: req["id"]=mid
    frame(json.dumps(req).encode())
    if mid is not None:
        for line in messages():
            obj=json.loads(line)
            if obj.get("id")==mid:
                if "error" in obj:
                    print(method,"RPC_ERROR",obj["error"].get("code"))
                    raise SystemExit(1)
                return obj["result"]
        raise SystemExit("stdio closed")
DIRECT=r'''
import socket
from pathlib import Path
def blocked(family,target):
    try:
        with socket.socket(family) as s:
            s.settimeout(1)
            s.connect(target)
    except OSError:
        return
    raise SystemExit(1)
blocked(socket.AF_INET,("192.0.2.7",443))
blocked(socket.AF_INET6,("2001:db8::7",443))
blocked(socket.AF_UNIX,str(Path.cwd().parent/"https.sock"))
assert Path("/etc/resolv.conf").read_text()=="nameserver 127.0.0.1\noptions timeout:1 attempts:1\n"
try:
    socket.getaddrinfo("fixture.invalid",443)
except socket.gaierror:
    print("direct_v4_v6_dns_unix=blocked")
else:
    raise SystemExit(1)
'''
try:
    send("initialize",{"clientInfo":{"name":"clean-native-acceptance","version":"1"}},1)
    send("initialized")
    print("unix_initialize=PASS")
    cmd=["/usr/bin/printf","sandbox-ok"]
    if mode in ("on","off"):
        cmd=["/usr/bin/curl","--silent","--max-time","3","--cacert",str(Path(work).parent/"cert.pem"),
             "--proto","=https","--write-out","\nCONNECT=%{http_connect} HTTP=%{http_code}\n","https://fixture.invalid/fixture"]
    if mode=="direct":
        cmd=["/usr/bin/python3","-c",DIRECT]
    r=send("command/exec",{"command":cmd,"cwd":work,
        "sandboxPolicy":{"type":"workspaceWrite","networkAccess":mode!="sandbox"},"timeoutMs":8000},2)
    code=r["exitCode"]
    out=r.get("stdout","")
    if mode=="sandbox":
        ok=code==0 and out=="sandbox-ok"
    elif mode=="on":
        ok=code==0 and out=="synthetic-ok\nCONNECT=200 HTTP=200\n"
    elif mode=="off":
        ok=code in (7,28,52,56) and out=="\nCONNECT=000 HTTP=000\n"
    else:
        ok=code==0 and out.strip()=="direct_v4_v6_dns_unix=blocked"
    print(mode,"PASS" if ok else "FAIL","exit=",code,
          "namespace_denied=","No permissions to create new namespace" in r.get("stderr",""),
          "connect=",next((line for line in out.splitlines() if line.startswith("CONNECT=")),"n/a"))
    sys.exit(0 if ok else 1)
finally:
    wire.close()
