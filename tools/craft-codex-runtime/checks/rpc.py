import base64, json, os, socket, struct, sys
mode=sys.argv[1]
sock="/client/app-server.sock"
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
try:
    send("initialize",{"clientInfo":{"name":"craft-acceptance","version":"1"}},1)
    send("initialized")
    if mode=="initialize":
        print("unix_initialize PASS")
        sys.exit(0)
    if mode=="sandbox":
        r=send("command/exec",{"command":["/usr/bin/printf","sandbox-ok"],"cwd":"/work",
            "sandboxPolicy":{"type":"workspaceWrite","networkAccess":False},"timeoutMs":8000},2)
        if r["exitCode"]!=0 or r.get("stdout")!="sandbox-ok":
            err=r.get("stderr","")
            print("command_exec_offline FAIL",r["exitCode"],"userns_denied","No permissions to create new namespace" in err)
            sys.exit(1)
        print("command_exec_offline PASS")
        sys.exit(0)
    if mode=="model":
        path="/work"
        thread=send("thread/start",{"model":"gpt-6.2-sol","ephemeral":True,"cwd":path,"approvalPolicy":"never","sandbox":"workspace-write"},2)
        print("effective_model",thread.get("model"),flush=True)
        assert thread.get("model")=="gpt-6.2-sol"
        tid=thread["thread"]["id"]
        turn=send("turn/start",{"threadId":tid,"input":[{"type":"text","text":"Reply with exactly ACK and no other text. Do not use tools.","text_elements":[]}]},3)["turn"]["id"]
        ack=False
        for line in messages():
            obj=json.loads(line); q=obj.get("params",{})
            if q.get("turnId")==turn and q.get("threadId")==tid and obj.get("method")=="item/completed":
                i=q.get("item",{})
                ack |= i.get("type")=="agentMessage" and i.get("text","").strip()=="ACK"
            if q.get("threadId")==tid and q.get("turn",{}).get("id")==turn and obj.get("method")=="turn/completed":
                status=q["turn"]["status"]
                print("terminal",status,"ack",ack)
                sys.exit(0 if status=="completed" and ack else 1)
        sys.exit(1)
    cmd=["/usr/bin/curl","--silent","--max-time","8","--proto","=https","--write-out","\nCONNECT=%{http_connect} HTTP=%{http_code}\n","https://www.cloudflare.com/cdn-cgi/trace"]
    r=send("command/exec",{"command":cmd,"cwd":"/work","sandboxPolicy":{"type":"workspaceWrite","networkAccess":True},"timeoutMs":10000},4)
    safe=set(r.get("stdout","").splitlines()) & {"loc=DE","CONNECT=200 HTTP=200","CONNECT=000 HTTP=000"}
    code=r["exitCode"]
    print("network",mode,code,sorted(safe))
    sys.exit(0 if (code==0 and {"loc=DE","CONNECT=200 HTTP=200"}<=safe if mode=="on" else code in (5,7,28,52,56) and "CONNECT=000 HTTP=000" in safe) else 1)
finally:
    wire.close()
