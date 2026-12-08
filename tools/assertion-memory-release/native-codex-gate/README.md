# Craft Base TEST native method gate (review-only)

This opt-in boundary is not an App Server, credential broker, or model caller.
It opens one upstream native Unix WebSocket per Base connection. It never
starts a second Codex turn to process a tool result, and doesn't wrap the Base
application. Use Linux Python 3.12+ with the reviewed websockets 15.0.1.

    python3 gateway.py --listen <absolute-private-Base-TEST-socket> \
      --upstream <absolute-physical-native-provider-socket> \
      --workdir <admitted-absolute-empty-provider-workdir> --socket-activation

Only an admitted Unix systemd socket FD at descriptor 3 is accepted with this
flag (matching LISTEN_PID, LISTEN_FDS=1, listening AF_UNIX SOCK_STREAM, exact
address). The socket node and immediate directory must meet the Base UID/mode
contract. Run this gate as the unprivileged provider-socket owner; only read
the provider socket and do not read authorization files. Each upstream connect
checks canonical file type/permissions/ownership and Linux kernel peer UID;
a reconnect re-admits the inode. Use the physical native socket, never the
legacy root bridge. Do not enable PrivateTmp without proving the approved
provider socket remains visible; expose no TCP listener.

One ephemeral thread per connection: exact Base startup config, empty MCP
status readback, explicit JSON-output turns on that thread, and only its two
registered native dynamic callback types and matching responses. Other
client methods and upstream requests abort the connection; unlisted global
notifications are never forwarded. No payload or credential diagnostics.
A gate is not a defense against a malicious provider manufacturing normal
model text; keep the provider under the admitted process/account and OS
restrictions. An unfiltered upstream mount into the Base container defeats this
boundary entirely. Do not mount it there or into Visual/PROD.

Checks: Python compile; three policy tests; real local two-Unix-WebSocket
synthetic test (requires available Unix bind) asserts one native turn and its
callback on the same stream, plus denial of getAuthStatus before upstream.
Before any rollout, check exact candidate from Base UID with real native
initialize, negative control methods on the gate only, no-model ephemeral
thread/opened scope/empty MCP status, TEST isolation; a separately authorized
synthetic live callback is still required to count as model acceptance.

## Socket-activated TEST on Linux

Render the optional TEST units with render_systemd.py. Supply the existing
provider's unprivileged numeric UID and GID, its verified native Unix rendezvous,
a dedicated empty TEST working directory, and a front path ending in
runtime-test/base/codex/app-server.sock. Do not supply the old privileged
relay or bind-mount the upstream endpoint or auth home into Base.

The unit expects the release's gateway.py in /opt/craft-codex-filter and a
dedicated virtual environment under /opt/craft-codex-filter/venv with the
requirements.txt dependency installed using the universal wheel and hash
verification. Stage those as root-owned. Prepare the immediate front-socket
directory as UID/GID 10000, mode 0700. Verify the rendered units with
systemd-analyze before installation. Activate only the TEST socket; the
existing provider is neither restarted nor exposed. Then initialize through
the gate and verify that an out-of-scope synthetic request closes at the gate
without reaching upstream. Mount only the front socket directory into Base.
