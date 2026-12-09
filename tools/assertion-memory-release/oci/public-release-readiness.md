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

## Independent product publication

On protected main, each service proposes its own component PR using
its own Release Please config and version manifest. A verified same-repo
merge starts only that component's publication. The old combined PR
branch is excluded from release routing.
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

Each product must pass its own provenance verification and anonymous
exact-digest pull before its draft is finalized. GHCR visibility or build
failures hold only that product. The workflow has no automatic visibility
change. A fresh runner verifies the released receipt and source tag, checks
that the product version is still the newest stable release for that
package, and promotes its public version and latest aliases without
rebuilding. A conflicting version alias or replay stops before that
product's alias updates.

The service catalog gives its source path, package name, Dockerfile,
health contract and TEST/PROD roles. Each service also owns the Release
Please config and mutable version manifest under its own directory. A
third catalog entry is covered by the routing test. A real new product
still needs its payload packager and smoke checks; the catalog validation
does not implement those product-specific adapters.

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
as the same-named environment secret. Paste the PEM as downloaded into the
environment secret in GitHub, or stream it from the approved secret store
using the helper below. The workflow fixes the public App ID (`6088266`)
and repository (`Bonzar/craft`). Keep the PEM out of Git, job output, and
repository-level secrets.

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
tools/assertion-memory-release/oci/install-release-proposal-secret.sh < "$KEY_FILE"
```

The helper checks the branch policy and encryption-key endpoint before
reading stdin, pipes the original PEM bytes into GitHub CLI for encryption, and reads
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
reads repository metadata via the API without checking out the PR. An unrelated main update can coexist with the proposal. A change to
that product's own manifest requires a refreshed proposal. The protected merge continues
to trigger publication on the existing closed event.

### Manager publication only (no deployment)

The normal manager Release Please component publishes a signed linux/amd64
Docker archive and receipt to an immutable public GitHub Release. It does
not publish to GHCR or enter application deployment and does not change
Base or Visual distribution. Repository Releases must be public, with
immutable releases enabled and the existing protected Actions attestation
and release-asset permissions. The manager requires a same-run readback of that policy before creating a draft, from a
separate protected job. Using the existing proposal App secret in the same
protected environment, it requests a repository-restricted Administration:read
token, performs only GET immutable-releases, and returns a boolean. The token
is revoked on job completion and never reaches build, attestation, asset
upload, or finalization. GitHub App settings and its existing installation
must already allow this read request; where absent, the owner must separately
approve that App permission and the updated installation once. A denied
mint/GET or non-true response prevents sealing. It never writes settings.
Manager source inputs are sealed by its
release-inputs.sha256; update that lock in the same source PR when changing
its shared canonical runtime modules or installer Compose.

The normal archive bootstrap also requires a separately verified sealed
archive of the official pinned Linux/amd64 Portainer image. Manager
Releases do not include or claim to supply this Portainer archive. Use the
existing supported transfer for the fixed upstream manifest and config if
the archive is not already available. Prepare both reviewed inputs and the
private JSON before invoking the documented manager/start.sh once.

### Возобновление уже созданного черновика Base или Visual

Если Release Please создал черновик, но сборка не началась, не публикуйте его
в интерфейсе и не создавайте тег отдельно. В том же workflow Release Please
на защищённой `main` передайте номер исходного PR в
`resume_product_draft_pr`. Оставьте остальные поля выключенными. Запуск
проверяет, что это слитый PR релизного бота с зелёной проверкой точной
ревизии, использует только совпадающий черновик и продолжает штатные
сборку, проверку подписи и публикацию. Повторное создание релиза не требуется.
Возобновление публикует точный digest, но не меняет `latest` и не запускает доставку на TEST.

### Восстановление Base или Visual до первого черновика

Если исходный закрытый запуск остановился на проверке PR **до создания
черновика**, обычное возобновление не подходит. Используйте только тот же
Release Please на защищённой main. Укажите исходный merged release PR,
ID его неуспешного запуска и два точных SHA: проверенную ревизию PR
(head) и исходный merge commit (source). Отключите остальные режимы.
Запуск подтверждает исходный product gate, политику неизменяемых релизов,
происхождение и ошибки точного закрытого запуска, отсутствие целевого тега
и любого релиза этой версии. Он публикует подписанный релиз из исходного
merge commit без изменения latest и без доставки на TEST или PROD.

Если POST черновика уже сработал, не повторяйте создание. Можно явно
указать ID того же пустого черновика восстановления: проверяется его
автор, точная метка происхождения, source, tag и отсутствие вложений.
Если в черновике уже есть вложения, автоматическое возобновление
останавливается для точной проверки существующей квитанции и не
пересобирает, не удаляет и не публикует его самостоятельно.

Релизный PR получает tagged только после независимой проверки immutable
релиза, точного коммита тега и подписи квитанции. При сбое одного лишь
заключительного шага возобновляйте только проверку статуса, а не создание
релиза. Она безопасно завершает переход при уже добавленном tagged и
повторно подтверждает состояние без записей, если pending уже отсутствует.
