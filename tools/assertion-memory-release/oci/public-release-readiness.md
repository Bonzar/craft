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

GitHub controls release immutability through its existing repository setting.
The producer does not query or modify that setting. It verifies the published
tag and source SHA and downloads the attached receipt to compare exact bytes.
It does not require an Administration token or a separate OCI Environment.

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

### One-time Release Please proposal credential

Install a GitHub App on only `Bonzar/craft` with repository Contents, Pull
requests, and Issues set to write. Keep the app outside branch protection
bypass lists. Its installation token does not need Packages or Administration.

Provision `configured-release-pr-proposal` before merging the workflow change.
Limit the environment to the protected `main` branch and apply no new
per-run approval to this proposal environment. The bootstrap secret writer
should accept one confidential input, `CRAFT_RELEASE_PR_APP`, and write it
as the same-named environment secret. Its JSON fields are `app_id` (GitHub
App ID as a string) and `private_key` (the PEM as a JSON string). Supply
it directly from the approved secret store to GitHub's encrypted
environment secret API. Keep the input out of Git, job output, and repository
secrets. The App ID and repository selection are sufficient for the action
to find the installation, so the input takes no separate installation ID.

Merging this workflow change to protected `main` triggers the existing
Release Please push job. That job mints a short-lived token scoped to
`Bonzar/craft` and creates or updates the standard release PR. The existing
protected merge of that PR triggers draft creation with `GITHUB_TOKEN`.
Check the push run for a linked release PR. A failure to mint the proposal
token stops the job. No manually dispatched run is required.

Use a custom deployment branch policy with exactly one branch rule named
`main` and no tag rules. Confirm the app installation lists only
`Bonzar/craft` and the three write scopes before loading its key. Use a
bootstrap identity authorized to write repository Environments. In an
authorized terminal, stream the existing protected PEM file into:

```bash
tools/assertion-memory-release/oci/install-release-proposal-secret.sh "$APP_ID" < "$KEY_FILE"
```

The helper checks the branch policy and encryption-key endpoint before
reading stdin, pipes the JSON into GitHub CLI for encryption, and reads
back only the secret name. Key retrieval and rotation belong to the
approved secret storage and GitHub App administration.

Set the nonsecret repository variable `CRAFT_RELEASE_PR_APP_BOT_ID` to the
GitHub numeric user ID of the installed App's bot account (GET
`/users/<app-slug>[bot]`, URL-encoding the brackets). This is the bot user
ID, distinct from the App ID. Verify the lookup returns the expected bot
login and type before saving the variable.

The proposal retains the existing Release Please branch and updates the
existing PR where possible. An unchanged proposal may emit no new event
and retains its original author. The read-only check runs on matching
opened, synchronize, and reopened events when the trusted App is the
sender. It requires the event's GitHub test merge to bind the exact base
and head and verifies that the PR still points to both revisions. It
reads repository metadata via the API without checking out the PR. A
stale base requires a refreshed proposal. The protected merge continues
to trigger publication on the existing closed event.
