# Public Base and Visual OCI release readiness

Source audited locally: main `783e8fb91aad2ac809e8607898ab225d4a08628e`.
Image recipes: OCI candidate `7f706a63c8ad448a981a0ea0db504b27760a0e29`.
The Base audit build used the normal non-release packager and an ephemeral CA
mount for pip TLS verification. Visual used the checked-in Dockerfile and
lockfile. Neither image is a released artifact.

Each Docker build context contained only the generated payload directory.
There was no context .dockerignore; the Dockerfiles copy only payload.
The local contexts had 254 Base files and 6 Visual files, plus Visual's
relative release symlink. The scan covered seven saved layers per image
and image config/history (9,044 Base and 5,085 Visual regular entries).
It checked credential filename and content patterns, SQLite magic,
.git and unexpected runtime configuration paths. The only signature hit
was byte-identical to the GnuTLS library in the pinned upstream image.
Offline Base imports and packaged local API/MCP smoke passed with the model
worker disabled. Visual manifest entrypoint smoke passed. This is a targeted
scan and does not replace auditing the exact artifact admitted for release.

The existing entry is `.github/workflows/release-please.yml` on protected
main and its pinned `prepare-craft-release-image.yml` reusable. Real
publication must preserve exact immutable release/tag/source validation,
packager and image SHA checks, and provenance attestation. The current
main hard-disables prepare_base, prepare_visual and test_stack, with
skip-github-release enabled and no active published-tag OCI dispatch.
The draft path must not stand in for a valid tag: the Base packager
requires the tag to peel to the exact source commit in release mode.
The review branch does not enable any publisher. A genuine exact-SHA
Base live gate and an approved operational caller are still required.

After an approved push, invoke `verify-public-release-image.sh` once per
product on a separate clean runner. Inputs are product, immutable GHCR
reference, source SHA and release tag. The script pulls anonymously by
digest and verifies the digest, linux/amd64 platform, revision and version
labels. Separately verify the pinned publisher's provenance. These are
independent checks from deployment to any environment.

## Automatic paired publication candidate

On a protected main push with product changes, Release Please proposes a
combined PR. Its same-repo merge is the only new publication trigger.
Release Please creates drafts with no remote tag. The reusable builder
admits only a fresh draft with an exact tag, numeric release ID and source
commit on protected main. A tag existing remotely, a completed release or
a response other than a positively identified 404 blocks the new build.
The temporary tag in the isolated source clone never leaves the runner.

The pack job runs local Base API/MCP and Visual checks and audits its actual
saved image before upload. The publisher verifies the same compressed
artifact SHA and the source, version and payload labels before registry write.
Live model evaluations run independently and do not participate in OCI
admission, packaging or publication.

This repository's release immutability setting needs an automated
Administration-read check. The current integration returns HTTP 403 on that
endpoint and the proposed OCI release Environment returns HTTP 404.
The bootstrapped environment must provide a repository-scoped read credential
and the publication flag. Neither credential nor environment is created here.

Both image attestations and anonymous exact-digest pulls must pass before
either draft is finalized. If GHCR creates a private package, anonymous
pull fails and neither draft is finalized nor latest updated. There is no
documented automatic visibility change used by this workflow. Each verified
receipt is attested, attached, and digest-checked before GitHub seals its
release. After both seals succeed, a fresh runner verifies again that the
receipts and images match and that both versions remain the newest stable
releases. Only then does it copy each exact registry digest to latest,
without rebuilding. A stale or partially published pair cannot move either
alias. The registry has no atomic two-package alias update: a network failure
between two alias writes can leave a partially updated alias pair. Coolify
and any redeploy consume immutable digest references and bypass this job.

Ordinary fork jobs, draft references, branch-only builds and repeated
finished tags cannot publish. This candidate does not activate TEST,
PROD or the previous transport. The hosted CI fixture has no write
capability and runs on public, source-only inputs with synthetic local tags.
