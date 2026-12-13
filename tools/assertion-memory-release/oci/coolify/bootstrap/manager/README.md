# Craft single-container manager

From the shared bootstrap directory, follow the signed Manager installation
below. The launcher requires a verified prebuilt image and exact image ID.

The one closed, mode-0600 JSON supplies `admin_password`, `server_ca`,
`server_chain` and `server_key`. The private certificate needs SAN
`portainer.craft.internal`. The entrypoint streams a Docker image archive from the approved cached image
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

Pass the verified `CRAFT_MANAGER_PREBUILT_IMAGE` and `CRAFT_MANAGER_CONFIG_FILE`
to `docker compose -f compose.base-test-one-call.yaml config --services`.
It must return only manager. Check the full render for no port publication
or host socket mount. Then require an isolated cold and repeat acceptance:
one outer container, one inner Portainer, no workloads, same state, healthy
private TLS, and rejection of unmarked data. The stock runtime test and
migration are pending.

## Optional TEST GitOps in the same call

### Protected PostgreSQL evidence for Base TEST

The TEST runtime owner provisions two fixed directories beside
`runtime-test/base/settings.json`. The signed Manager launcher validates
and mounts them read-only into its nested engine. Both directories must
be present together and owned by root. The files must be readable by
Base UID 10000 and the independently provisioned `gh` must be executable.

| Directory | Exact files |
| --- | --- |
| `runtime-test/base/release-proof` | `craft-oci-receipt.json`, `oci-manifest.json`, `receipt.bundle.jsonl`, `image.bundle.jsonl` |
| `runtime-test/base/release-trust` | `gh`, `trusted-root.jsonl` |

The existing protected Base release signs the immutable release receipt
and OCI manifest separately. Stage their original bytes and matching
GitHub attestation bundles for the one published digest. Verify the
verifier binary and TUF trust snapshot independently of the candidate
image. The signed TEST profile binds the payload ledger, exact settings
hash and role document hash. Keep private settings out of published
artifacts and use only their checked hash for the release.

The Manager mounts make the directories visible to the nested Docker
daemon. The protected `delivery/portainer/base-test` Compose must also
mount them at `/run/craft-base-release` and
`/run/craft-base-release-trust`, read-only with
`bind.create_host_path: false`. Enable
`ASSERTION_RUNTIME_EXPECT_STORAGE=postgresql` in the same approved
delivery commit that pins the PG image and its fixed PostgreSQL sidecars.
Adding the proof mounts alone to a running SQLite service can cause a
startup refusal.

The existing Portainer bootstrap creates absent stacks and checks
existing settings. It does not stage host evidence or rewrite the live
Base TEST stack. The current PG GitOps writer expects the above Base
layout already in the protected ref. An approved first cutover needs
both TEST host provisioning through the signed Manager release and a
scoped fast-forward writer for the exact TEST delivery commit. Keep TEST
on its existing layout until those operations and the ledger fix are
coordinated.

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

Run the entrypoint from the parent bootstrap directory or by its full path.
GitHub Actions builds Manager through the existing `oci/pack-image.sh` flow.
For development, build with the Manager Dockerfile and the OCI directory as
context in Cloud or CI. The Dockerfile-specific ignore list limits the build
context to the reviewed Manager and GitOps sources. Keep private JSON and
deployment state outside the checkout.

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

### Outer Docker build cache

The signed Manager image includes
`/usr/local/share/craft-manager/bootstrap/manager/host-buildkit-gc.json`.
It targets the host's default `docker` builder on Docker Engine 29.10.1
with BuildKit 0.35.1. It keeps a 256 MiB cache reserve, targets at most
1 GiB of cache and tries to leave 5 GiB disk free. It collects eligible
private build-cache records. Live image references, volumes and the
signed rollback archive remain managed by their existing owners. Active
or shared records can leave usage above the GC target.

Before an approved host Docker restart, confirm the target version,
driver and policy with `docker version` and `docker buildx inspect default`.
Extract the file from the verified Manager image. Verify the release and
check the exact resulting `daemon.json` with
`dockerd --validate --config-file <staged-file>`. If a host config already
exists, retain it for rollback and merge only `builder.gc` during review.
Apply the validated config in the approved window. Then compare the effective
builder policy, signed working image, both lane health checks and rollback
identity with the preflight. Restore the original host config if verification
fails. The Manager launcher neither writes the host configuration nor
restarts host Docker.

### Native Codex gateway packaged inside Manager

The same immutable Manager image contains both native filter workers; there is
no second installer, standalone artifact, systemd rollout, or new published
port. These workers only filter Base's native Unix WebSocket protocol. The host
native App Server remains the already authorized provider; its authorization
directory and legacy bridge are never mounted in the Manager, Base, or Visual.

Add `"native_gate":{"uid":1001,"gid":1001,"rendezvous":"/run/example/app-server.sock"}`
to the closed Manager JSON, substituting the authorized host provider's actual
numeric UID/GID and canonical native rendezvous. The approved physical
`/tmp/codex-daemon-<uid>` directory is mounted **read-only in Manager only**.
Each lane uses its own Base-enforced socket and provider-side workdir. Set
`capture_app_server_socket` to `/run/craft-base-model/app-server.sock` and
`capture_app_server_workdir` to an admitted root-owned 0555 empty directory
under `/var/lib/craft-codex-base-test-*` or `/var/lib/craft-codex-base-prod-*`,
as applicable. Workdirs exist on the provider host, not in the image. The
launcher creates only per-lane `runtime-*/base/manager-codex` directories
(0700, Base UID/GID 10000); it does not read credentials or provision a host
provider. Base and Visual image pins, storage, network and public addresses do
not change.

Run the **normal signed Manager install** with both existing lane flags. The
launcher rejects an in-place change if the current browser configuration does
not byte-match the rendered inputs. Neither this gate nor its migration changes
nginx or DNS. Manager binds its new lane directories over the same logical nested
mount locations; it leaves the old host systemd sockets and directories untouched.
Both workers run under the existing provider UID/GID, with no network namespace
routes, supplementary groups or Linux capabilities. If either worker is not
ready, Manager does not report ready.

First migration acceptance: drain in-flight work, retain the legacy listeners,
and verify both mounted front sockets by native initialize, exact ephemeral scope,
empty MCP status and rejection of an inadmissible method as Base UID 10000. Check
four application health endpoints, known image pins and both existing browser
origins. A live model call requires its own authorized synthetic acceptance. The
shared Docker reload can cause a brief TEST and PROD outage; the live host provider
is not restarted. On failure restore the exact prior signed Manager and its original
closed configuration from the deployment's verified rollback, without removing
volumes, changing app images, or restarting the legacy provider. The previous
listeners remain valid because Manager never writes their directories. Once
replacement is confirmed, the obsolete host units can be retired under the same
migration approval; never retire them while the rollback still needs them.
Once no prior version depends on the host units, rollback between Manager-owned
versions switches both gateway workers with the ordinary Manager version.

#### Keep existing TEST Hosted Sites routes unchanged

Internal Base `hosted_sites` capability does not require publishing it through
the browser gateway. Where the active TEST ingress does not currently publish
the two Hosted Sites MCP routes, provide the full closed Manager configuration
with `test_lane.hosted_sites_ingress: false` for the Manager-owned socket
migration. This is a deployment input, not a secret or an edit to an active
nginx file. Keep the prior closed configuration available for rollback.

Leave the setting absent for an existing installation that already publishes
these routes; this preserves its previous render. To opt in explicitly for TEST
with `true`, the Base capability and protected gateway must both be present.
Changing the intended public ingress is a separate reviewed release change, not
an automatic side effect of migrating native sockets. PROD behavior is unchanged.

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

### Shared native migration on the existing Yandex VPC gateway

Use the reviewed stock release assets and their matching bootstrap directory.
The released Manager needs the historically expected private Gateway reply
prefix explicitly declared in the existing VLESS block, or it is lost when
Docker recreates Manager. This is not a change to the public egress policy:
only `198.19.0.0/16` is admitted for this legacy migration, via the existing
bridge, and unrelated traffic must still select `craftvless`.

Use a protected integrated candidate config as input. It already specifies
the existing provider's `native_gate`, both lanes, and the explicit
`test_lane.hosted_sites_ingress: false` where TEST doesn't publish those
routes. The Git-defined stock launcher emits a separate root-only closed file
beside that candidate (so the relative lane mounts are unchanged):

```sh
CRAFT_MANAGER_CONFIG_FILE=/secure/integrated-candidate.json     bash manager/start.sh --prepare-yandex-vpc-config /secure/approved-vpc-candidate.json
```

This copies the input without exposing credentials and sets only
`egress.gateway_return_cidrs: ["198.19.0.0/16"]`. A different preexisting
route policy is rejected; this helper is for the exact documented Yandex
legacy restoration rather than a general policy editor. Keep the original
working pre-migration config and its exact verified prior Manager image,
and the approved Compose replay, separately. Both images must already be
loaded and source/signature verified before an outage window.

On that specific migration from signed 1.9.2, set the existing exact Compose
project, the signed prebuilt target refs and the emitted closed configuration
as in the normal stock install, then use the stock operation:

```sh
bash manager/start.sh --switch-shared-from-legacy-yandex     /secure/approved-rollback.compose.json <approved-rollback-SHA256>
```

The launcher first verifies the legacy pin, original shared bindings, both
live ingress files byte-for-byte, and baseline on both native and Web paths.
The candidate and fallback each qualify independently named TEST/PROD native
initialize/deny (no model turn), protected loopback ingress and public HTTP
paths. App/container IDs and mounts, both named volumes, the existing private
ports and ingress bytes must match the baseline. Under rollback it replays the
pinned Compose plan without re-rendering nginx and makes one exact guarded
compatibility pin inside the prior 1.9.2 Manager namespace. Existing or
conflicting rules are verified or refused, never silently replaced. There is no
host route, provider or retired standalone service action. The conditional
legacy step is obsolete once the rollback version itself honors declarative
return routes. Use only during the approved shared outage; schedule the
bounded launcher in a detached operator session so losing SSH doesn't
interrupt recovery.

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
