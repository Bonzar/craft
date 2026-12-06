"""Internal HTTP gates using the real Base and Visual protocol."""
import importlib.util
import json
from pathlib import Path
import sys
import urllib.error
import urllib.request

mode,lane,identity=sys.argv[1:]
control=Path("/control")
if mode=="serve-visual":
    spec=importlib.util.spec_from_file_location("visual_origin",control/"asset-origin.py")
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with module.make_server(Path(identity),(control/"visual-token").read_text().strip(),
                            port=8829,environment=lane) as server:
        server.serve_forever()
    sys.exit(0)

def request(url,headers=None,body=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url,data=body,headers=headers or {}),timeout=2) as r:
            return r.status,r.headers,r.read(1<<20)
    except urllib.error.HTTPError as e:
        return e.code,e.headers,b""

stage="dispatch"
try:
    if mode=="base":
        origin=json.loads((control/"base.json").read_text())["public_origin"]
        graph="http://127.0.0.1:8891/api/v1/"
        mcp="http://127.0.0.1:8893/memory/mcp"
        stage="revision"
        assert Path("/release/REVISION").read_text().strip()==identity.split("-",1)[0]
        stage="health"
        assert request(graph+"health")[0]==200
        stage="browser_auth"
        assert request(graph+"capabilities")[0]==401
        stage="browser_session"
        h={"Origin":origin,"Content-Type":"application/json"}
        status,headers,_=request(graph+"session",h,
            json.dumps({"password":(control/"owner-password").read_text().strip()}).encode())
        assert status==200
        h.update(Cookie=headers["Set-Cookie"].split(";",1)[0],**{"Sec-Fetch-Site":"same-origin"})
        stage="capabilities"
        assert request(graph+"capabilities?queue_status=1",h)[0]==200
        stage="mcp_auth"
        payload=b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
        h={"Accept":"application/json, text/event-stream","Content-Type":"application/json",
           "mcp-protocol-version":"2025-11-25"}
        assert request(mcp,h,payload)[0]==401
        stage="mcp_tools"
        h["Authorization"]="Bearer "+Path("/state/mcp-token").read_text().strip()
        status,_,body=request(mcp,h,payload)
        assert status==200 and b"memory_status" in body
    elif mode=="visual":
        stage="visual_current"
        endpoint=f"http://127.0.0.1:8829/memory-visual-{lane}-read"
        h={"Content-Type":"application/json"}
        assert request(endpoint,h,b'{"op":"current"}')[0]==401
        h["Authorization"]="Bearer "+(control/"visual-token").read_text().strip()
        status,_,body=request(endpoint,h,b'{"op":"current"}')
        assert status==200 and identity.encode() in body
    else:
        raise ValueError("unknown probe")
except (AssertionError, KeyError, OSError, ValueError):
    print(f"readiness_failed:{stage}", file=sys.stderr)
    raise SystemExit(1)
