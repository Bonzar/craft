# Monium Logs credential boot binding (opt-in)
Do not install this unit or selectors as part of Base activation. The archive is
source only. A separate authorized Collector operator verifies the signed release,
copies the loader to /usr/local/lib/assertion-monium and the .service.opt-in file
to /etc/systemd/system/assertion-monium-logs-lockbox.service. There is no [Install]
and nothing touches the existing Traces template or current selectors.

Before switching either lane, configure both exact Lockbox versions in root-owned
/etc/assertion-monium/logs-lockbox-v1.json with schema monium-logs-lockbox/v1 and
versions.test and versions.prod. The existing project-specific secret IDs are pinned
in code. Verify the official yc executable at /usr/local/bin/yc and root-controlled
profiles assertion-monium-logs-test and assertion-monium-logs-prod. Each must already
authenticate as its distinct scoped principal with lockbox.payloadViewer on its one
secret (plus documented custom KMS access, if applicable); do not use broad admin
or an implicit ambient profile. Profile identity, binary and ACL are not established
by installing this package. No tokens or payload values in Git or logs.

The separately approved per-instance Logs drop-in starts with
[Unit] Requires=assertion-monium-logs-lockbox.service and
After=assertion-monium-logs-lockbox.service. Under [Service] set a mandatory
EnvironmentFile to /run/assertion-monium-lockbox/<lane>/<pinned-version>.env,
and append only the same-lane Logs overlays to the existing Traces config args.
systemd reads the root-only 0600 files; the Collector UID has no Lockbox access.
The oneshot has no RemainAfterExit, so a new boot or isolated subsequent start
can stage both versions again without persistent payload; staging is idempotent.
If the loader or either identity is unavailable, the opted-in service start
fails closed. Restore both exact Traces-only selectors if paired rollout fails.

Pre-stage and validate both lanes, verify synthetic delivery in TEST then move
immediately to PROD, restore TEST on PROD failure. Source delivery does not
turn on app Logs sender or collect real data. No new resident daemon.
