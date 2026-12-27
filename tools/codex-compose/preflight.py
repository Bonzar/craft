"""Single activation check, no model or application data."""
import http.client
import json
import os
import ssl
import subprocess
import urllib.parse

def check():
    if os.getresuid() != (1002,)*3 or os.getgroups():
        return False
    url = urllib.parse.urlsplit(os.environ["HTTPS_PROXY"])
    if url.hostname != "127.0.0.1" or url.username or url.password:
        return False
    host = "codex-cloud-backend.chatgpt.com"
    tunnel = http.client.HTTPConnection(url.hostname, url.port, timeout=12)
    tunnel.set_tunnel(host, 443)
    tunnel.connect()
    ctx = ssl.create_default_context()
    ctx.set_alpn_protocols(["h2"])
    with ctx.wrap_socket(tunnel.sock, server_hostname=host) as sock:
        if (sock.version(), sock.selected_alpn_protocol()) != ("TLSv1.3", "h2"):
            return False
    messages = [
        {"id":1,"method":"initialize","params":{"clientInfo":{"name":"craft_stage","version":"1"}}},
        {"method":"initialized","params":{}},
    ]
    with subprocess.Popen(
            ["/usr/local/bin/codex","app-server","--listen","stdio://"],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            text=True) as proc:
        proc.stdin.write(json.dumps(messages[0]) + "\n")
        proc.stdin.flush()
        for line in proc.stdout:
            event = json.loads(line)
            if event.get("id") == 1:
                ok = "0.180.0" in event.get("result",{}).get("userAgent","")
                proc.stdin.write(json.dumps(messages[1]) + "\n")
                proc.stdin.close()
                return ok and proc.wait(5) == 0
    return False

if __name__ == "__main__":
    raise SystemExit(0 if check() else 1)
