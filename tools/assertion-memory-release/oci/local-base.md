# Local Base release candidate

Run on an isolated Linux Docker machine with private checkout and at least
4 GiB of scratch capacity. From the checkout:

```sh
bash tools/assertion-memory-release/oci/local-base.sh EXACT_COMMIT /absolute/path/private-input.json
```

The single mode-0600 user-owned input holds paths to existing approved
credential material:

```json
{
  "approved_vless_profile": "/private/approved-test-xray.json",
  "approved_codex_home": "/private/approved-clean-codex-home"
}
```

The profile is owner-readable to the Base UID (10000) and must satisfy the
loopback and outbound allowlist validator. Codex authorization is mounted
read-only. No profile is created, copied to Git, or inferred from existing
sessions. The launcher generates credentials within a new private scratch
volume, uses the production packager and image audit, and does not publish
an image or use an existing Base database. The tag v0.0.0 exists only in a
disconnected scratch clone. No host ports are exposed. The local disposable
container and volume are removed on exit and its local image is retained
for verification.

The live verification requires successful HTTPS through Base's loopback
proxy, a sandboxed app-server child HTTPS check, and an accepted synthetic
reply from the effective GPT-6.2-Sol model. Keep the Docker sandbox intact
if the child process is denied.
