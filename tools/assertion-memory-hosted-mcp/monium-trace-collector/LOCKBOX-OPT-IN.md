# Monium Logs Collector credentials (opt-in; no deployment by archive)
The ordinary signed Base archive delivers configuration source only. The existing
Collector root operator owns configuration deployment; Base deploy rights cannot
authorize it. Existing per-instance Traces unit and EnvFile stay unchanged.

With prior approval and an authenticated audit-safe ingress, use native host
systemd-creds to stage one credential per instance. Encrypt a small YAML overlay
for otlphttp/monium_logs.headers.Authorization (the complete Application-Key
header string), named monium-logs-test.yaml or monium-logs-prod.yaml respectively.
Neither value nor ciphertext belongs in the release. Use exact per-lane Lockbox
version pins and store each ciphertext at the renderer's private path. Restore
confirmed defaults rather than guessing if either private upload is unavailable.
Never use printable stdin, env, process arguments, debug, or logs for the key.

render_dropins.py renders both per-instance opt-in additions from the verified
release digest and two distinct credential versions. Collector receives the
decrypted YAML by systemd's %d path and has no provider/Lockbox rights; no loader,
extra unit, app credential env var, or intermediary plaintext file required.
Before enabling delivery, ensure the current process/config and independent
readback for both projects; TEST then immediately PROD, revert both if either
does not become healthy. Actual binary/systemd validation is not a build claim.
