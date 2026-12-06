"""Transient fixture: no production profile, backend/socket or upstream."""
import json
import os
from pathlib import Path
import selectors
import signal
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time

root = Path(sys.argv[1])
work = root / "empty"

def run(*argv):
    return subprocess.check_output(argv, text=True)

class Quiet:
    daemon_threads = True
    def handle_error(self, *_):
        pass

class Backend(Quiet, socketserver.ThreadingUnixStreamServer):
    pass

class Proxy(Quiet, socketserver.ThreadingTCPServer):
    pass

class HTTPS(socketserver.BaseRequestHandler):
    def handle(self):
        with tls.wrap_socket(self.request, server_side=True) as link:
            link.settimeout(3)
            if link.recv(8192).startswith(b"GET /fixture "):
                link.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nsynthetic-ok")

class Connect(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        header = b""
        while not header.endswith(b"\r\n\r\n") and len(header)<8192:
            byte=self.request.recv(1)
            if not byte:
                return
            header+=byte
        if not header.startswith(b"CONNECT fixture.invalid:443 HTTP/"):
            self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        with socket.socket(socket.AF_UNIX) as peer, selectors.DefaultSelector() as sel:
            peer.connect(str(root/"https.sock"))
            print("proxy_received_CONNECT=fixture.invalid:443",flush=True)
            self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            sel.register(peer,selectors.EVENT_READ,self.request)
            sel.register(self.request,selectors.EVENT_READ,peer)
            while batch:=sel.select(4):
                for key,_ in batch:
                    data=key.fileobj.recv(8192)
                    if not data:
                        return
                    key.data.sendall(data)

def background(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()

def rpc(mode, env):
    subprocess.run(["/usr/sbin/runuser","-u","craft-operator","--","/usr/bin/python3",str(root/"rpc.py"),
                    mode,str(work)],env=env,cwd=work,timeout=15,check=True)

def stop_signal(*_):
    raise SystemExit(2)

signal.signal(signal.SIGTERM,stop_signal)
assert os.getuid()==0 and not any(work.iterdir())
links=json.loads(run("ip","-j","link","show"))
assert {x["ifname"] for x in links}=={"lo"}
assert not run("ip","-4","route","show","default").strip()
assert not run("ip","-6","route","show","default").strip()
assert Path("/etc/resolv.conf").read_text()=="nameserver 127.0.0.1\noptions timeout:1 attempts:1\n"
assert not run("ss","-H","-lun","sport = :53").strip()
print("clean_profile=PASS namespace_loopback_only=PASS no_default_v4_v6=PASS resolver_fixture=PASS",flush=True)
tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls.load_cert_chain(root/"cert.pem",root/"key.pem")
with Backend(str(root/"https.sock"),HTTPS) as backend, Proxy(("127.0.0.1",0),Connect) as proxy:
    os.chmod(root/"https.sock",0o600)
    background(backend)
    background(proxy)
    url=f"http://127.0.0.1:{proxy.server_address[1]}"
    env={"PATH":"/opt/craft-codex/bin:/usr/bin:/bin","HOME":str(work),"CODEX_HOME":str(work),
         "HTTPS_PROXY":url,"https_proxy":url,"HTTP_PROXY":url,"http_proxy":url,"NO_PROXY":"","no_proxy":""}
    proc=subprocess.Popen(["/usr/sbin/runuser","-u","craft-operator","--",str(root/"codex"),
                           "app-server","--listen",f"unix://{work}/app.sock"],
                          cwd=work,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            if (work/"app.sock").is_socket():
                break
            if proc.poll() is not None:
                raise RuntimeError("Codex exited before socket became ready")
            time.sleep(.2)
        assert (work/"app.sock").is_socket() and work.stat().st_mode & 0o777==0o700
        print("private_socket_health=PASS",flush=True)
        rpc("sandbox",env)
        rpc("on",env)
        proxy.shutdown()
        proxy.server_close()
        rpc("off",env)
        rpc("direct",env)
    finally:
        proc.terminate()
        proc.wait(timeout=4)
        backend.shutdown()
