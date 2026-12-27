"""Single activation check, no model or application data."""
import http.client
import json
import os
import ssl
import stat
import subprocess
import tempfile
import urllib.parse

def sandbox_ready():
    result = subprocess.run(
        ["/usr/local/bin/codex", "sandbox", "linux", "--", "/bin/echo", "sandbox-check"],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=8, check=False)
    return result.returncode == 0 and result.stdout == b"sandbox-check\n"


def check():
    if os.getresuid() != (1002,)*3 or os.getgroups():
        return False
    if os.environ.get("CODEX_HOME") != "/home/codex/operator":
        return False
    info = os.lstat(os.environ["CODEX_HOME"])
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 1002
            or stat.S_IMODE(info.st_mode) != 0o700):
        return False
    if not sandbox_ready():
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
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
            ["/usr/local/bin/codex","app-server","--listen","stdio://"],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=errors,
            text=True) as proc:
        proc.stdin.write(json.dumps(messages[0]) + "\n")
        proc.stdin.flush()
        for line in proc.stdout:
            event = json.loads(line)
            if event.get("id") == 1:
                result = event.get("result", {})
                ok = ("0.180.0" in result.get("userAgent", "")
                      and result.get("codexHome") == "/home/codex/operator")
                proc.stdin.write(json.dumps(messages[1]) + "\n")
                proc.stdin.close()
                status = proc.wait(5)
                errors.seek(0)
                return (ok and status == 0 and
                        not any(b"failed to install system skills" in line for line in errors))
    return False

if __name__ == "__main__":
    raise SystemExit(0 if check() else 1)
