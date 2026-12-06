"""Synthetic, fixed-input smoke. Emit outcome only, never server messages."""
import json
import os
import select
import subprocess
import tempfile
import time
import urllib.request


def proxied_probe():
    proxy = urllib.request.ProxyHandler({"https": "http://127.0.0.1:18483"})
    with urllib.request.build_opener(proxy).open(
        "https://www.cloudflare.com/cdn-cgi/trace", timeout=12
    ) as response:
        if response.status != 200:
            raise RuntimeError("Base VLESS HTTPS check failed")


def run():
    proxied_probe()
    print("Base VLESS HTTPS PASS", flush=True)
    program = ["/opt/craft/codex-via-vless.sh", "app-server", "--listen", "stdio://"]
    with tempfile.TemporaryDirectory(prefix="craft-local-rpc-") as cwd:
        with subprocess.Popen(program, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, bufsize=0) as child:
            deadline = time.monotonic() + 90
            buffer = bytearray()

            def frames():
                while True:
                    while b"\n" in buffer:
                        raw, _, rest = buffer.partition(b"\n")
                        buffer[:] = rest
                        yield json.loads(raw)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([child.stdout], [], [], remaining)[0]:
                        raise TimeoutError("Timed out waiting for app-server")
                    data = os.read(child.stdout.fileno(), 65536)
                    if not data or len(buffer) + len(data) > 2**22:
                        raise RuntimeError("App-server output stopped or exceeded limit")
                    buffer.extend(data)

            def send(method, params=None, request_id=None):
                value = {"method": method}
                if params is not None:
                    value["params"] = params
                if request_id is not None:
                    value["id"] = request_id
                child.stdin.write(json.dumps(value).encode() + b"\n")
                if request_id is not None:
                    for message in frames():
                        if message.get("id") == request_id:
                            if "error" in message:
                                raise RuntimeError(f"{method} rejected")
                            return message["result"]

            try:
                send("initialize", {"clientInfo": {"name": "craft-local-smoke", "version": "1"}}, 1)
                send("initialized")
                result = send("command/exec", {
                    "command": ["/usr/local/bin/python", "-c",
                                "import urllib.request; r=urllib.request.urlopen('https://www.cloudflare.com/cdn-cgi/trace', timeout=8); assert r.status==200"],
                    "cwd": cwd, "timeoutMs": 12000,
                    "sandboxPolicy": {"type": "workspaceWrite", "networkAccess": True},
                }, 2)
                if result["exitCode"] != 0:
                    raise RuntimeError("App-server child HTTPS check failed")
                print("App-server child VLESS HTTPS PASS", flush=True)
                thread = send("thread/start", {"model": "gpt-6.2-sol", "ephemeral": True, "cwd": cwd,
                                               "approvalPolicy": "never", "sandbox": "workspace-write"}, 3)
                if thread.get("model") != "gpt-6.2-sol":
                    raise RuntimeError("Unexpected effective model")
                thread_id = thread["thread"]["id"]
                turn = send("turn/start", {"threadId": thread_id, "input": [{
                    "type": "text", "text": "Reply only with CRAFT-LOCAL-ACK. Do not use tools.",
                    "text_elements": [],
                }]}, 4)["turn"]["id"]
                observed = False
                for message in frames():
                    params = message.get("params", {})
                    if params.get("threadId") != thread_id:
                        continue
                    if message.get("method") == "item/completed" and params.get("turnId") == turn:
                        item = params.get("item", {})
                        observed |= item.get("type") == "agentMessage" and item.get("text", "").strip() == "CRAFT-LOCAL-ACK"
                    if message.get("method") == "turn/completed" and params.get("turn", {}).get("id") == turn:
                        if not observed or params["turn"].get("status") != "completed":
                            raise RuntimeError("Synthetic model answer or completion missing")
                        print("GPT-6.2-Sol synthetic app-server answer PASS", flush=True)
                        break
            finally:
                child.terminate()


if __name__ == "__main__":
    try:
        run()
    except Exception as error:
        raise SystemExit(f"Local live smoke failed: {type(error).__name__}") from None
