import json
import socket
import subprocess
import time

for _ in range(30):
    try:
        with socket.create_connection(("127.0.0.1", 22222), timeout=0.5):
            pass
        break
    except OSError:
        time.sleep(0.15)
else:
    raise SystemExit("isolated receiver not listening")

for product, account, command in (
    ("base", "assertion-cfg-base-test-deploy", "configured-base-test"),
    ("visual", "assertion-cfg-vis-test-deploy", "deploy-visual test " + "0"*40 + " " + "0"*64),
):
    ssh = ["/usr/bin/ssh", "-F", "/dev/null", "-p", "22222", "-T", "-o", "BatchMode=yes",
           "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
           "-o", "UserKnownHostsFile=/proof/known_hosts", "-o", "GlobalKnownHostsFile=/dev/null",
           "-i", f"/proof/{product}", f"{account}@127.0.0.1"]
    for wire, expected in ((command, "test_receiver_no_archive"), ("id", "command_denied")):
        result = subprocess.run([*ssh, wire], input=b"", capture_output=True, timeout=10)
        if not result.stdout:
            raise RuntimeError(f"{product} synthetic SSH exit {result.returncode}: {result.stderr.decode().strip()[-300:]}")
        assert result.returncode == 1 and json.loads(result.stdout) == {"status":"rejected","error":expected}
print("Compose TEST ssh, pinned host, scoped identities and fail-closed forced commands: PASS")
