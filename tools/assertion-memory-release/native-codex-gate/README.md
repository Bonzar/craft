# Craft Base native method gate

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

For a failed TEST source, first read the existing Base job status for its phase,
timestamp, and frozen dispatch outcome. The gate does not read or change that
receipt. Check the TEST service journal around that timestamp, for example
`journalctl -u craft-codex-base-test.service --since ... --until ...`. A
`native_gate_failure` record contains only the fixed fields `direction`,
`stage`, and `failure`: policy rejection, malformed payload encoding,
protocol/handshake failure, explicit upstream rejection, transport/disconnect,
upstream EOF while work is pending, deadline/cancellation, or internal failure. There are no frames, identifiers, file paths, tokens,
close reason text or exception strings. Records are limited to two per
classification per minute per gateway process; already admitted normal peer
closures are quiet. A failure trace does not prove the provider turn failed
or permit automatic redispatch of an unconfirmed frozen job.
A gate is not a defense against a malicious provider manufacturing normal
model text; keep the provider under the admitted process/account and OS
restrictions. An unfiltered upstream mount into the Base container defeats this
boundary entirely. Do not mount the raw App Server socket or authorization home in TEST, PROD or Visual.

Checks: Python compile; three policy tests; real local two-Unix-WebSocket
synthetic test (requires available Unix bind) asserts one native turn and its
callback on the same stream, plus denial of getAuthStatus before upstream.
Before any rollout, check exact candidate from Base UID with real native
initialize, negative control methods on the gate only, no-model ephemeral
thread/opened scope/empty MCP status, TEST isolation; a separately authorized
synthetic live callback is still required to count as model acceptance.

## Separate socket-activated TEST and PROD on Linux

The renderer only writes unit files into a fresh directory; it does not
activate a service. Omitting `--stage` renders TEST as before. PROD must be
explicitly selected with `--stage prod`, and the running manager must
separately admit the PROD lane. Provision the chosen stage under the
canonical parent of the closed manager configuration:

| Stage | Dedicated front socket suffix | Dedicated provider-side workdir |
|---|---|---|
| TEST | `runtime-test/base/codex/app-server.sock` | `/var/lib/craft-codex-base-test-empty` |
| PROD | `runtime-prod/base/codex/app-server.sock` | `/var/lib/craft-codex-base-prod-empty` |

The immediate front directory must be owner-only, UID/GID 10000:10000,
mode 0700. Use a separate, canonical empty workdir for each stage, owned by
root and mode 0555. Supply the admitted native Codex rendezvous and its
unprivileged numeric UID and GID from protected outside configuration.
Neither stage uses the legacy privileged relay.

```sh
python3 render_systemd.py --stage prod \
  --front "$RUNTIME_ROOT/runtime-prod/base/codex/app-server.sock" \
  --native-rendezvous "$NATIVE_RENDEZVOUS" --uid "$PROVIDER_UID" --gid "$PROVIDER_GID" \
  --workdir /var/lib/craft-codex-base-prod-empty --out "$EMPTY_UNIT_DIR"
systemd-analyze verify "$EMPTY_UNIT_DIR/craft-codex-base-prod.socket" \
  "$EMPTY_UNIT_DIR/craft-codex-base-prod.service"
```

The units expect the release's `gateway.py` and virtual environment in
`/opt/craft-codex-filter`. Stage these as root-owned and install the
dependency from `requirements.txt` using the hash-verified wheel. After
admitting the inputs, install and activate only the selected stage's socket.
No restart of the provider or the other stage is needed.

Mount only the selected stage's front socket directory read-only in its
Base container at `/run/craft-base-model`. The TEST socket is never mounted
in PROD, or vice versa. Base sets `service.capture_app_server_socket` to
`/run/craft-base-model/app-server.sock` and
`service.capture_app_server_workdir` to its provider-side workdir above.
There is no TCP port for either gate; private browser HTTPS is an independent
ingress. Stages can use the same already authorized native provider and
therefore share its account quota. That does not share the front socket,
workspace, or admitted thread/tool scope, and does not require another login.

Verify from the selected stage that the front socket has UID/GID
10000:10000 and mode 0600, the upstream and other front socket aren't
mounted in Base, native initialize succeeds, and an unapproved method
closes at the gate without reaching upstream. Check that any authorized
live acceptance uses synthetic input and that its native tool result returns
in the same turn.

### Install a pinned gate revision for TEST only

1. Select the reviewed full lowercase commit SHA in `Bonzar/craft` and the
   verified SHA-256 of that revision's `gateway.py`. Fetch
   `tools/assertion-memory-release/native-codex-gate/gateway.py` from the exact
   GitHub commit via the approved repository artifact route (not `main` or a
   local checkout). Verify the downloaded bytes against that SHA-256 before
   staging anything. Install once, root-owned, non-symlink, without replacing
   any existing revision, at
   `/opt/craft-codex-filter/test-revisions/<commit>/gateway.py` with
   root-owned, non-group-writable parent directories and file mode 0644. Use
   the existing reviewed Python/WebSockets environment unchanged.
2. Render the existing TEST settings to a fresh directory, adding
   `--stage test --gateway-revision "$GATE_REVISION"` to the renderer invocation.
   Confirm with `systemd-analyze verify`: the TEST socket file is unchanged and
   the TEST service differs only in the gate script path. The renderer rejects
   this option for PROD. Preserve the previous TEST service file for rollback.
3. During an authorized TEST window, install only the rendered TEST service
   file and reload systemd units. Restart only `craft-codex-base-test.service`;
   keep its socket unit, Base containers and provider running. Confirm the
   effective entry path and digest, then verify TEST native initialize,
   ephemeral sandbox and empty MCP, and the denied method as above, without
   calling `turn/start`. Check that PROD's entry path, digest and active
   timestamp are unchanged. If TEST verification fails, restore the previous
   TEST service file, reload units, restart only the TEST service and repeat
   the no-model checks. Neither rollback nor the update replaces
   `/opt/craft-codex-filter/gateway.py` or modifies PROD.
