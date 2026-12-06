# Craft image producer (candidate)
 
`prepare-craft-release-image.yml` is reusable only; it has no scheduled, push, or
release trigger. No package is published until a trusted workflow calls it on
protected main for a published immutable release. It verifies tag prefix,
tag-to-commit binding, and ancestry. It stages the existing Base kit or verified
Visual static archive; the narrow context excludes local state and repository
credentials. Current deployment or pre-existing releases are not changed.

For each Release Please component whose `release_created` output is true,
pass `product` (`base` or `visual`), its precise `release_tag`, and `source_sha`.
Release Please does not trigger a downstream release-event workflow when
using the default `GITHUB_TOKEN`; call this workflow explicitly. The caller must
allow `contents: read` and `packages: write` for this reusable job. The internal
pack job has only `contents: read`; the isolated publisher is the only job with
`packages: write`. It loads, validates and pushes the one exact image built on
the prior runner. No PAT is needed for publishing.

| Output | Use |
| --- | --- |
| `image` | `ghcr.io/bonzar/assertion-memory[-visual]@sha256:…`; pass this exact string to TEST, then to PROD after smoke. |
| `image_digest` | Exact verified registry manifest SHA256. |
| `source_sha`, `release_tag` | Immutable GitHub release identity. |
| `payload_sha256` | SHA256 of the existing archive before OCI wrapping; not the OCI manifest digest. |

The registry tag is for human lookup only and is namespaced by release plus
workflow run; the image reference by digest is the deployment contract. GitHub
creates new container packages private by default; confirm these package
names are private before allowing the first live run. Coolify needs a separate
read-only registry credential on the VM. Never put its credential in an image.
The compressed image handoff artifact is kept for one day.

Both images run as UID 10000 and are built for `linux/amd64`, matching the current
VM. Base needs its existing runtime JSON, writable private `/state` volume,
owner enrollment and MCP credentials at runtime, plus the separately configured
model transport. Its entry point sets the Base release identity from the admitted
archive. Visual uses the existing portable-static origin on 8829 and requires
`MEMORY_VISUAL_STAGE=test|prod` at runtime. Both applications currently bind to
loopback by design. Expose only the intended browser routes through a same-network-
namespace ingress/proxy (e.g. sidecar attached to each app), never publish Base's
private MCP port to the internet. This image publisher does not provision ingress,
Codex, Coolify, or runtime secrets. The merge gate should independently smoke those
parts before real promotion.
