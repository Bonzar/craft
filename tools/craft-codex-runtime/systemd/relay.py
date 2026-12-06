import json, os, selectors, socket, socketserver, subprocess, sys, threading
from pathlib import Path

runtime = Path("/run/craft-codex-service")
binary = "/opt/craft-codex/bin/codex"
proxy_port = 18483

def bridge(server_class, endpoint, connect):
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                with connect() as peer, selectors.DefaultSelector() as sel:
                    sel.register(self.request, selectors.EVENT_READ, peer)
                    sel.register(peer, selectors.EVENT_READ, self.request)
                    while events := sel.select(60):
                        for key, _ in events:
                            data = key.fileobj.recv(65536)
                            if not data:
                                return
                            key.data.sendall(data)
            except OSError:
                return
    class Server(server_class):
        daemon_threads = True
        def handle_error(self, *_):
            pass
    return Server(endpoint, Handler)

def serve():
    path = runtime / "bridge"
    with bridge(socketserver.ThreadingUnixStreamServer, str(path),
                lambda: socket.create_connection(("127.0.0.1",proxy_port),timeout=5)) as server:
        os.chmod(path,0o600)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        return subprocess.call(["/usr/bin/unshare","--net","--","/bin/sh","-ec",
            'ip link set lo up; exec /usr/bin/python3 "$1" child',"sh",__file__])

def nested():
    assert {i["ifname"] for i in json.loads(subprocess.check_output(["/usr/sbin/ip","-j","link","show"]))} == {"lo"}
    def upstream():
        s=socket.socket(socket.AF_UNIX)
        s.connect(str(runtime/"bridge"))
        return s
    with bridge(socketserver.ThreadingTCPServer,("127.0.0.1",18484),upstream) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        proxy=Path("/etc/craft-codex/proxy-url").read_text().strip()
        profile=Path("/etc/craft-codex/profile-path").read_text().strip()
        env={"PATH":"/opt/craft-codex/bin:/usr/bin:/bin","HOME":"/var/lib/craft-codex/work",
             "CODEX_HOME":profile,"HTTPS_PROXY":proxy,"HTTP_PROXY":proxy,
             "https_proxy":proxy,"http_proxy":proxy,"NO_PROXY":"","no_proxy":""}
        return subprocess.call(["/usr/bin/setpriv","--reuid=craft-operator","--regid=craft-operator",
             "--init-groups","--no-new-privs",binary,"app-server","--listen",
             "unix:///run/craft-codex-service/client/app-server.sock"],env=env,cwd=env["HOME"])

if __name__=="__main__":
    sys.exit(nested() if len(sys.argv)>1 else serve())
