# Craft image producer (candidate)
 
`prepare-craft-release-image.yml` is reusable only; it has no scheduled, push, or
release trigger. No package is published until a trusted workflow calls it on
protected main. By default it accepts only a published immutable release. It verifies tag prefix,
tag-to-commit binding, and ancestry. It stages the existing Base kit or verified
Visual static archive; the narrow context excludes local state and repository
credentials. Current deployment or pre-existing releases are not changed.

For each Release Please component whose `release_created` output is true,
pass `product` (`base` or `visual`), its precise `release_tag`, and `source_sha`.
Release Please does not trigger a downstream release-event workflow when
using the default `GITHUB_TOKEN`; call this workflow explicitly. The caller must
allow `contents: read`, `packages: write`, `attestations: write`, and `id-token: write`
for this reusable job. The internal
pack job has only `contents: read`; the isolated publisher is the only job with
`packages: write`. It loads, validates and pushes the one exact image built on
the prior runner, then creates official GitHub build provenance for that registry
digest. No PAT is needed for publishing or attestation.

### Staged draft admission (disabled by default)

The orchestrator may eventually provide an optional numeric string
`draft_release_id`. This path also requires the repository variable
`CRAFT_ENABLE_DRAFT_IMAGE_ADMISSION` to equal `true`; leave it unset until
the full acceptance pipeline is checked. The producer uses the official release
API by numeric ID (not the published tag endpoint) and requires the precise
product tag, draft and unpublished state, no prerelease, and
`target_commitish` equal to the exact full SHA supplied by Release Please. That
SHA must already be an ancestor of the protected main workflow commit. An
existing Git tag must peel to the same SHA; absence is allowed for a draft.
A branch name or mutable reference is never resolved as a substitute.

After opt-in, this path can create the normal run-qualified candidate image and
attestation. It neither creates/releases the draft nor marks any candidate
accepted. The orchestrator must re-check the draft ID, tag and SHA before attaching
the acceptance receipt and must only promote the digest recorded in the
immutable published release. Redeployment reads that receipt, not a mutable
registry tag or a second call to this image builder.

| Output | Use |
| --- | --- |
| `image` | `ghcr.io/bonzar/assertion-memory[-visual]@sha256:…`; pass this exact string to TEST, then to PROD after smoke. |
| `image_digest` | Exact verified registry manifest SHA256. |
| `attestation_url` | GitHub build provenance URL for that registry digest. |
| `source_sha`, `release_tag` | Immutable GitHub release identity. |
| `payload_sha256` | SHA256 of the existing archive before OCI wrapping; not the OCI manifest digest. |

The registry tag is for human lookup only and is namespaced by release plus
workflow run; the image reference by digest is the deployment contract. GitHub
creates new container packages private by default; confirm these package
names are private before allowing the first live run. Coolify needs a separate
read-only registry credential on the VM. Never put its credential in an image.
The compressed image handoff artifact is kept for one day. GitHub stores the
attestation. Since the repository is public, GitHub uses public Sigstore
transparency for workflow and image subject name/digest metadata. This does
not change package visibility or publish its layers.

After authenticating to GHCR with read-only package access, verify before rollout:
```sh
gh attestation verify "oci://$IMAGE" --repo Bonzar/craft \
  --signer-workflow Bonzar/craft/.github/workflows/prepare-craft-release-image.yml \
  --source-ref refs/heads/main
```
Also match the signed image's OCI revision/version labels to the publisher's
outputs. GitHub's attestation source ref and commit identify the controller
workflow on protected main; packaging uses the independently verified release
tag commit, which also appears in the image label.

Both images run as UID 10000 and are built for `linux/amd64`, matching the current
VM. Base needs its existing runtime JSON, writable private `/state` volume,
owner enrollment and MCP credentials at runtime, plus the separately configured
model transport. Its entry point sets the Base release identity from the admitted
archive. Visual preserves the existing authenticated relay on 8829. Set
`MEMORY_VISUAL_STAGE=test|prod` and `CREDENTIALS_DIRECTORY` to a read-only
directory containing the lane's `asset-token` (64 lowercase hexadecimal
characters). The relay checks the current pointer and manifest/asset digests;
the existing Sites/standalone gateway must still present the expected owner
authorization and route. Unauthenticated requests are not accepted. The optional
`MEMORY_VISUAL_STATE_ROOT=/opt/craft/visual` switches to the existing public
static mode: do not use that mode if the gateway has not independently enforced
the private, authenticated owner route.

Base browser and MCP bind loopback in `browser_listener.py` and
`portable_runtime.py`; Visual binds loopback in `asset-origin.py`. No app exposes
a bind-address override. Expose only intended routes through a same-network-
namespace ingress/proxy (e.g. a standard sidecar attached to each app); never
publish Base's private MCP port to the internet. This image publisher does not
provision ingress, Codex, Coolify, owner authorization, or runtime secrets. The
merge gate should independently smoke those parts before real promotion.
