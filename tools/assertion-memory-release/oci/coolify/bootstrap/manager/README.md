# Craft single-container manager

From the shared bootstrap directory:

```sh
CRAFT_MANAGER_CONFIG_FILE=/absolute/path/to/manager.json \
  bash manager/start.sh
```

The one closed, mode-0600 JSON supplies `admin_password`, `server_ca`,
`server_chain` and `server_key`. The private certificate needs SAN
`portainer.craft.internal`. The build uses the pinned DinD image and the
Alpine packages curl and jq. The entrypoint streams a Docker image archive from the approved cached image
when the nested daemon lacks it. It never pulls Portainer from the network.
No workload images are imported at bootstrap.

The outer project has one privileged DinD container, two named state volumes,
one read-only config mount and zero published ports. Portainer runs only
inside its Docker Engine, with that engine's private socket. Its TLS port
is published to loopback inside the manager namespace. No public or host
loopback port is created by the outer Compose project. Codex stays external.

Bootstrap starts only Portainer on a fresh installation. It does not create
Base/Visual stacks, environments or release credentials. Keep their existing
release workflows independent. Reserve four distinct Compose project names
for Base TEST, Visual TEST, Base PROD and Visual PROD, each with its own
non-external app network, state volumes and credentials. The isolated
application projects share a single Docker environment. Portainer CE
environment-wide Standard access does not guarantee TEST/PROD write isolation
there. Do not reuse existing environment-wide release credentials with the
shared endpoint. Prove stack-scoped authorization before enabling any
workflow against it. Existing approved transport is also out of scope for
this offline draft.

The two volumes are independently portable as a paired stopped snapshot.
Keep the input file separate. Reuse only a matched pair from this layout
and preserve the inner engine store ownership marker. Back up each old engine
and Portainer store separately before later migration. Do not merge Docker
data roots or overwrite Portainer databases. An existing runtime's restart
policy is part of its engine state, so a workload-free installation uses a
fresh pair. This draft performs no legacy adoption or cleanup.

Releases use the published GHCR digest and native Portainer stack actions.
The manager does not depend on a local registry, SSH receiver or HTTPS
readiness proxy. Verify GHCR manifest and layer access from the nested
engine before enabling release delivery. Host registry access and healthy
Portainer alone do not prove this route. Keep the automatic archive workflow
out of the cutover until its supported transport has been reviewed.

Render with `docker compose -f compose.base-test-one-call.yaml config --services`.
It must return only manager. Check the full render for no port publication
or host socket mount. Then require an isolated cold and repeat acceptance:
one outer container, one inner Portainer, no workloads, same state, healthy
private TLS, and rejection of unmarked data. The stock runtime test and
migration are pending.

## Optional TEST GitOps in the same call

To enable the scoped GitOps bootstrap add `"test":{"base":{},"visual":{}}`
to the same closed JSON. Profile values are passed privately to Portainer as
stack environment, never to Git; fill the maps with the existing isolated TEST
settings. First prepare the two protected safe seed refs and ensure their
Compose mounts, networks and digests belong to the intended TEST stacks without
secrets in Git. Neither this invocation nor adding the key sets the GitHub
delivery readiness variable. It creates no permanent Portainer access key and
does not touch PROD or legacy stacks. With the key omitted the old
manager-only startup remains supported. The former empty-engine `accept` check
is only for manager-only startup; enabled startup returns the scoped stack
readback instead, not a workload health receipt. A failure at this final step
exits nonzero while leaving the underlying manager up for safe inspection;
running again checks existing exact matches and does not redeploy them.

A verified prebuilt amd64 manager image can be loaded from the same offline
release kit before startup, or pulled at its exact manifest digest where
GHCR is available. Supply `CRAFT_MANAGER_PREBUILT_IMAGE` (the fixed
`craft-platform-manager` repository, with explicit tag or digest) and
`CRAFT_MANAGER_PREBUILT_ID` (the receipt's expected Docker image ID).
The same one-call entrypoint checks that loaded identity before any Compose
change and checks the running identity, using no build or pull in this mode.
The published content and release receipt must be authenticated before
invocation; a local image tag alone is not accepted as identity.

The same private input may optionally contain an inner_dns array of one
to three distinct numeric private VPC resolver addresses (IPv4 private
ranges or IPv6 ULA). Confirm reachability from the intended nested network;
public, loopback, link-local and malformed inputs are rejected. Omission
preserves the old startup with no configured override. The addresses
configure both the inner daemon's container default and a newly created
Portainer explicitly; an existing Portainer with different explicit DNS
is not replaced automatically. No fallback resolver is added. Registry
access from the inner daemon itself is a separate reachability check.

An optional top-level `"docker_hub_mirror":"https://mirror.gcr.io"` configures
only the nested Docker daemon's standard Docker Hub cache. Omit the key for
unchanged registry behavior. The value is a fixed, verified HTTPS endpoint;
arbitrary mirrors, credentials and other URLs are not accepted. Keep the
ingress reference pinned as `nginx@sha256:…`: the logical Docker Hub name and
digest are unchanged, and explicit GHCR references do not go through this
mirror. Cache misses still follow Docker's native Hub behavior; verify the
chosen digest from the deployment network. No host daemon or route changes.

## Repository sources and release boundary

From this repository, run the entrypoint from the parent bootstrap directory
(or by its full path). The Compose build context is the OCI directory so the
image consumes the same GitOps validation modules as the release tests, not
a second embedded copy. The Dockerfile-specific ignore list allows only these
modules and the manager runtime sources into the image build context. Keep
the private JSON outside the checkout; no credential values, runtime addresses
or deployment state belong in Git.

Before installing on an existing host, use a separately verified manager
artifact with its source pin, archive checksum (for offline transfer), Linux
amd64 platform manifest and config identities. Staging source does not publish
that artifact, prepare the two protected seed refs, enable a GitHub gate, or
authorize applying it against the existing Docker/Portainer state. Confirm
registry and Git reachability from the actual deployment environment before
enabling TEST GitOps. There is deliberately no manager or PROD release workflow
added by this source.

### One call with the signed manager release

Before installation verify the attested archive and receipt from the
immutable manager GitHub Release against the trusted signer workflow/ref
and release source. This is separate from application distribution. For
a fresh VM also obtain a sealed archive of the official Portainer image
pinned by portainer-manifest.json: the manager release does not provide it.
With the two verified local files and a single closed manager JSON:

    CRAFT_MANAGER_CONFIG_FILE=/secure/manager.json \
      CRAFT_MANAGER_PREBUILT_ARCHIVE=/verified/craft-platform-manager-linux-amd64.tar.gz \
      CRAFT_MANAGER_PREBUILT_ARCHIVE_SHA256=<signed-transfer-sha256> \
      CRAFT_MANAGER_PREBUILT_IMAGE=<signed-image-tag> \
      CRAFT_MANAGER_PREBUILT_ID=<signed-platform-manifest-or-config-ID> \
      CRAFT_PORTAINER_ARCHIVE=/verified/pinned-portainer-linux-amd64.tar \
      CRAFT_PORTAINER_ARCHIVE_SHA256=<verified-portainer-transfer-sha256> \
      bash manager/start.sh

Use the verified receipt's platform manifest as the image ID for
containerd-backed Docker, or its config digest when the local classic
Docker store reports config IDs. The launcher checks both transfer hashes
before loading either image, then verifies the selected architecture and
manager ID before changing Compose state. It loads Portainer only through
the verified private nested engine. It does not retrieve the two archives
from public links or interpret their signatures; authenticate them first.

### Optional signed TEST Codex gateway companion

The protected release commit opts in exactly one Manager version through
[the checked-in capsule policy](/.github/release-services/manager/test-gate-capsule.json).
Its `tag` must be the exact Manager release tag, its `stage` must be
`test`, and its `schema` and `files` must match the supported capsule
schema and SHA-256 of the exact `gateway.py`, `render_systemd.py`, and
`requirements.txt` Git blobs. There is no repository variable to set.
An absent policy or one pinned to a different release leaves the ordinary
Manager archive and receipt unchanged. A matching policy with incorrect
pins fails before signing or uploading the companion.

The normal first protected publishing run signs
`craft-native-gate-test-capsule.tar.gz` with the Manager archive and
receipt; the receipt binds the capsule to that release, source and TEST.
Verify its GitHub attestation and hashes against the immutable release.
Publication never installs or activates the gateway and never touches TEST
or PROD runtime. Ordinary Manager startup does not consume the companion.

An operator can explicitly request a **read-only** host plan by running
the verified release-source launcher with
`CRAFT_TEST_GATE_PIN_FILE` and `CRAFT_TEST_GATE_RELEASE_DIR` set to the
protected absolute inputs and invoking
`bash manager/start.sh --plan-test-gate-capsule`. The planner verifies
identity, ownership and loaded TEST unit/socket state; even a valid plan
returns 20 without installing or restarting anything. Activation is not
implemented by this command. It requires a separately reviewed TEST
handoff, a confirmed session drain and an explicitly authorized bounded
TEST service restart with rollback. PROD and the provider keep their
existing boundaries.

### Optional VM-side VLESS egress

To send public traffic from the manager and nested stacks through VLESS, set
`egress.vless_outbound` to a private Xray VLESS outbound object from the
subscription config. The supported envelope is `protocol: vless`, `settings`
with one `vnext` entry, and optional `streamSettings`. Keep this value in the
same mode-0600 manager JSON, never in Git or an image. The upstream must resolve
to a public IPv4 endpoint. Provide existing private DNS addresses in
`inner_dns` when they must remain reachable directly. Do not use host networking.
The old path remains unchanged if `egress` is omitted.

The optional `egress.gateway_return_cidrs` list pins only explicit private
IPv4 return networks to the existing container bridge, even with the public
default routed through VLESS. Set the private origin subnet of the deployment
and the managed API Gateway's documented VPC source range (for Yandex API
Gateway, `198.19.0.0/16`). For example,
`["10.128.0.0/24", "198.19.0.0/16"]`; replace the first entry on a VM move if
the origin subnet changes. It never opens a port or authorizes requests:
the pinned TLS origin and separate gateway proof still apply. Public traffic,
including GHCR, remains on VLESS. No host routes are changed. Do not add Docker
bridge subnets, broad RFC1918 blocks or arbitrary public addresses.

The manager pins its transport endpoint and the configured private resolvers
before changing any defaults inside its own network namespace. Its public
IPv4 and IPv6 defaults are attached to TUN only; no direct default remains
when the tunnel exits. Connected container networks stay local. This does not
change host SSH, Codex, or the surrounding VM network. Docker starts only
after route verification; loss of Xray stops the nested engine.

The manager's publication runs only after the exact same-repository release
bot PR is merged into protected `main`. The release workflow runs in the
protected push context of `main`, never on a pull-request ref. GitHub is asked
for the PR associated with the exact push SHA; other pushes do not publish.
It still verifies the corresponding PR check and the immutable release
policy before publishing.

### Opt-in portable TEST lane

Use `manager/start.sh --test-lane` and the absolute
`CRAFT_MANAGER_CONFIG_FILE`. The opt-in host renderer uses Python 3.
Keep the existing independent `test.base` and `test.visual` profiles. Add:

    "test_lane": {
      "base_browser_upstream": "http://my-base-test:8891",
      "visual_upstream": "http://my-visual-test:8829",
      "https_hostname": "owner-test.internal.example",
      "nginx_image": "nginx@sha256:<verified official nginx image digest>"
    }

The startup itself creates the dedicated inner `craft-test-browser` network
and starts one stock nginx container with a read-only filesystem, nonroot
identity and no capabilities. Each separate TEST Compose supplies that
network as external, with its own unique alias. Keep state, credentials and
release refs independent. No host nginx, second installer or additional
service daemon is required. Without `host_bind_ip`, no port is published
at either Docker level. To make the owner browser reachable from a trusted
private network, explicitly add e.g. `"host_bind_ip": "10.10.0.15"`; this must
be an actual, approved private host interface reachable via private DNS.
Only TEST HTTPS on 443 is then published. The deployment firewall still
restricts the intended audience; nginx never routes to MCP, Portainer or
Codex. Base enforces the owner browser authentication and CSRF as before.

Beside the closed input put only `runtime-test/base/settings.json` (0600,
UID 10000), `runtime-test/base/codex/` (0700, UID 10000) and the dedicated
`runtime-test/ingress-tls/` bundle. The bundle contains `chain.pem` and
`key.pem` for the operator's already trusted TEST certificate and exactly
the configured hostname. The key must be mode 0400 or 0600, UID 101, and
the public chain must be readable by UID 101. Mount the two Base inputs
read-only from `/run/craft-runtime/test/base/` in the Base stack alone.
No Base files, Docker socket or secrets are passed to nginx. The allowed
nginx-only TLS bundle is mounted read-only; the launcher renders its own
`nginx.conf`. Identical repeats keep the instance; unexpected config or
image drift fails rather than adopting an unrelated ingress.

For a separately hosted Base use e.g.
`https://base-test.internal.example:443`: private DNS/firewall must route
only to its protected browser ingress. The certificate must match that
private DNS name and be verifiable by the nginx image trust bundle or
the operator's optional `ingress-tls/base-ca.pem`. The owner browser sees
one HTTPS origin; preserve its Host, Origin, Cookie and CSRF requests.
Base `public_origin` is the owner's HTTPS origin, not this private upstream.

Manager 1.6.1 does not implement this contract. Use the reviewed source or
a later verified image declaring lane contract 1. The manager archive
contains the matching host launcher files in
`/usr/local/share/craft-manager/bootstrap`. Prepared immutable seed refs,
verified app images, pinned nginx image availability to the nested engine,
trusted DNS/TLS inputs and live acceptance are still deployment inputs.

### Explicit PROD lane

Do not copy TEST credentials or bind its Codex socket into PROD. After real
TEST acceptance of the exact immutable Base and Visual receipts, prepare
existing protected refs `delivery/portainer/base-prod` and
`delivery/portainer/visual-prod`. Each contains one respective service in
`compose.json`, digest pinned to that accepted release and no private
values. The GitOps helper uses its existing private repository source
without changing TEST refs or stack names. No promotion or branch creation
is triggered by this launcher; existing automatic delivery remains TEST-only.

Use the same manager instance and the same closed configuration. Add a
`prod` map and `prod_lane` object with the corresponding structure used
by `test` and `test_lane`, but distinct browser aliases, closed Base
secrets, upstream targets and HTTPS hostname. Run `manager/start.sh
--test-lane --prod-lane` when both lanes are configured. The verified manager
image must declare both contracts. A genuinely PROD-only installation may
use only `--prod-lane` when **both** `test` and `test_lane` are absent
from the closed config. It is not a route for disabling TEST on an existing
instance; do not remove TEST settings from an existing combined manager. A
first PROD provisioning still requires
admitted inputs: it is not activated implicitly by publication of an image.

The production inputs live beside the manager config in `runtime-prod`:
the separate Base settings are `stage=prod`, `state_directory=/state`, with
its own distinct public origin and no TEST socket references. The canonical
native `base/codex/app-server.sock` is a real owner-only UID 10000 Unix
socket in a dedicated socket-only directory; its Base-container target must
be `/run/craft-base-model/app-server.sock`. Provide separate TLS material
under `runtime-prod/ingress-tls` with the same UID/mode rules. Child
PROD stacks mount only `/run/craft-runtime/prod/base/…`; separate
`craft-base-prod` Compose project-named state ensures a different volume
from TEST. Both PROD stacks attach only to `craft-prod-browser`.
Without explicit `prod_lane.host_bind_ip` neither Docker layer publishes
PROD HTTPS. If both stages publish privately, they require distinct
approved host interfaces and distinct browser DNS names. Do not use flag
omission to remove a deployed PROD; no cleanup or automatic downgrade
is part of the PROD opt-in.

### Existing HTTPS gateways to private Visual ingress

This is explicit per-lane opt-in and does not change default rendering.
Enable it only for an already-authorized gateway with connectivity to
the private VPC. Use the normal TEST lane with its actual RFC1918
`test_lane.host_bind_ip` and exact public owner hostname in both
`test_lane.https_hostname` and Base runtime `public_origin=https://…`.
The manager publishes only that private interface's TCP 8443 (TEST) or
8444 (PROD) in gateway mode. PROD has a separate certificate/private key,
gateway proof, public browser hostname and existing independent browser network.
The established public gateway continues to use HTTPS port 443. VPC
routing and a firewall rule limited to the approved gateway source are
external prerequisites, not managed or opened by the launcher.

Place the two exact files `runtime-<stage>/ingress-tls/gateway-only` (contents
`1` plus LF) and `runtime-<stage>/ingress-tls/gateway-key` (one freshly generated
256-bit secret as lowercase hex plus LF) beside the existing TLS files.
Both are local mode 0400/0600, owned by the launcher account. If either input
is missing or invalid when the other is present, or a private bind was not
provided, rendering fails. Once a guarded config has been generated, losing
both inputs also refuses to render a weaker config. Keep both files in
protected provisioned inputs;
the higher-security mode is not inferred from a live request. In this mode
the generated nginx configuration is deliberately private (UID 101, 0400);
do not dump it with `nginx -T`, include it in logs, or track it in Git.

The existing gateway's private HTTP integration uses an HTTPS URL at a
backend DNS name that resolves to the private VM NIC **from the gateway**.
The origin must serve a trusted chain matching that backend TLS name; a
public CA cannot issue the origin certificate for a private IP alone.
For Yandex API Gateway, keep the HTTP `Host` equal to the private TLS
hostname, not the public gateway domain: the provider verifies the
origin certificate against that header. Store the exact private hostname
(plus LF, mode 0400/0600) in `runtime-<stage>/ingress-tls/gateway-origin-host`.
After matching the private Host and the independently provisioned
`X-Craft-Gateway-Proof`, nginx sends the pinned public owner hostname
upstream. The browser's `Origin` remains unchanged; do not forward
user-supplied alternate Host or gateway proof values. This mode has no
plaintext or untrusted-CA fallback.
The existing `base-ca.pem` affects nginx-to-Base TLS only, not gateway-to-nginx.

nginx discards Cloud Gateway-added transport/identity headers and forwards
only allowlisted browser headers. Pass request content/method/query
and response cookies from the same public origin. The nginx guard denies
wrong hosts and missing/wrong proof, removes the proof from all upstream
requests and does not replace Base session, Origin or CSRF checks. Keep
TEST and PROD on their established distinct domains; do not set a wider
cookie Domain. Use only `/visual` and `/api/v1/`; platform admin,
Portainer and MCP remain unavailable. In a combined manager launch keep
both existing lane flags; changing an outer published port can recreate
the manager and is not a zero-interruption PROD operation.

### Controlled first TEST gate handoff

Ordinary Manager publication and startup do not invoke this host path.
Only use the signed release's extracted TEST planner and host helper in a
protected root-owned directory; never extract unverified layers to a
working host or give the running Manager container host systemd access.

When host-local `gh` is unavailable, the same protected release operator
that supplies the ordinary Manager archive pins may independently verify
the exact release on its already trusted GitHub-attestation controller.
On that controller only, use `oci/prepare-verified-manager-host-handoff.py`
with the three release files and the separately approved source SHA, tag
and release ID. It verifies each signature, exact signer/source and
hosted runner, immutable GitHub metadata and tag, and reconstructs the
receipt from the actual Manager archive and capsule. The existing
release workflow first performs a check-only invocation after sealing
an opted-in TEST capsule; it emits no host proof. An operator can produce
the canonical proof only after the exact first protected push and exact
Manager post-seal check both completed successfully. An immutable tag
alone, including a tag left by a failed check, does not suffice. The
proof is not rollout authorization or a candidate asset.

Use the authenticated archive SHA from that controller to rehash the
host's staged Manager archive **before extracting/executing any script
from it**. Through the existing protected operator invocation, pass
`CRAFT_TEST_GATE_VERIFIED_HANDOFF_FILE` (root-owned 0600, outside the
candidate asset directory) and
`CRAFT_TEST_GATE_VERIFIED_HANDOFF_SHA256` (the controller's independently
pinned proof hash, never a hash discovered from an untrusted candidate)
together. The host then rehashes all three files, checks exact immutable
metadata, signer/TEST identity, archive and capsule hashes and holds
the verified capsule bytes through install. It needs no host GitHub
credentials or CLI in this explicit mode. Without both pins the old
independent host-attestation path is unchanged, or a partial option is
rejected. A compromised preverification controller is not independently
caught on the host in this mode, the same distinction as ordinary
Manager preverified archive delivery.

The first predecessor has no coordinated drain. The protected rollout
operator must supply an exact root-owned 0600 cold grant bound to the
candidate release/source, approved previous and next unit/script digests,
same socket config, and unchanged outside-TEST witness. The authorization
explicitly permits interrupting in-flight **TEST gate** work for at most
five minutes. No new activation starts in the final 45 seconds of that
window (reserved for rollback). This is not a warm drain implementation.
No application queue, open connection count, or elapsed time authorizes
the handoff.

The explicit `--apply-test-gate-capsule` branch requires
`CRAFT_TEST_GATE_PIN_FILE`, `CRAFT_TEST_GATE_RELEASE_DIR` and
`CRAFT_TEST_GATE_COLD_GRANT_FILE`. It verifies the signed release and
predecessor before persisting rollback intent. On the first approved apply only, if the
fixed root-owned TEST state directory does not exist, the launcher initializes
it as 0700 after verifying the candidate, approved predecessor and outside
witness. Planning and recovery never initialize it; do not create it manually.
Only then does the launcher stop
the existing TEST socket **and** service, change only the pinned TEST
service script path, and restart that same pair. Startup requires the
fixed FD3-ready journal event from the current TEST process/invocation;
it does not start a model turn or send a request to the gate. A journal
owned by the rollout operator survives interruption. The separately
invoked `--recover-test-gate-capsule` branch uses only the original
protected pin and that journal; no second candidate or fresh grant can
turn a recovery into another apply. It restores exact old bytes or
stops if outside state is no longer known. The old gate's rollback
witness is process/socket only because it does not emit the new signal.

PROD and the provider are checked by static/load/start fingerprints
without restart, file edits, new permissions, or extra mounts. No blanket
permission to run host commands is installed by this package.
