# Simple Base release

TEST and PROD use the same protected Base receiver. The receiver admits the
selected GitHub assembly as before. Under the existing instance deploy lock, it
rechecks the launch selector and refuses a conflict with that instance's
current-only retention marker before touching application files.

The receiver stages and verifies the exact archive and refuses a build without
the manifest-covered integrated Graph contract before preparing or switching
anything. It uses the physical installed path
`releases/<revision>-<inner archive SHA-256>`. A verified, already prepared
copy of the selected build is reused. Otherwise, the existing protected
`prepare` hook provisions that target's `venv` from the approved dependencies.
A failed preparation leaves the running release and `current` unchanged.
Only a different prepared target changes the `current` symlink.

The existing supervisor receives a bounded command in the target directory to
start or restart **only Base**, including its integrated Graph. The receiver
waits up to 30 seconds for the supervisor command, not for application
readiness or exit. A successful handoff is not a health result. This path does
not prune the previous prepared release, add an activation journal or switch
back automatically. For manual rollback, select an earlier compatible
integrated-Graph assembly and run the same protected release operation. Keep
the predecessor available; do not use current-only retention with this path.

## Launch configuration

The canonical TEST and PROD receivers use one root-owned file,
`/etc/assertion-release/simple-base-launch-pair-v1.json`, with exactly the
keys `test` and `prod`, each containing the absolute supervisor argv for
its existing, independently authorized Base supervisor. Both commands are
validated before either can be selected. A missing file leaves both in
ordinary mode. Invalid, one-lane legacy selectors and current-only for
either lane refuse both. The archive cannot select a command.

At commissioning only, the trusted host owner must prove both fixed
Base supervisors (including the existing TEST migration prerequisite),
hold both canonical deploy locks, and publish the whole pair by one atomic
rename. Remove the pair under these same locks to disable it. Writers must
coordinate with these locks; REVIEW DOES NOT install a host writer, update
systemd, or prove commissioning on live TEST. Installing the receiver
file alone does not activate this mode.

Runtime data, configuration and secrets stay outside managed release
directories. The receiver/bootstrap Python is separate from the prepared
target's `venv/bin/python`. The actual service launch must use that prepared
interpreter with `-B` (or an equivalent policy applied to the actual Python
process). A flag or variable on the receiver or on the supervisor request alone
does not stop a separately supervised runtime from writing bytecode into the
manifest-controlled application files. Use the instance's existing approved
Base startup command with the selected release's working directory and
identity; the runtime generation is the inner tar SHA-256, not the GitHub
transport ZIP SHA-256. Confirm the existing Base-only handoff on both lanes
before setting either selector; this PR does not install or configure them.

## Existing installations

Both fixed receivers import root-owned code from
`/etc/assertion-release/shared`. An ordinary application release does not
update it. The adoption helper's `--check` is read-only, and its first-adoption
`--apply` rejects a different existing shared package; it is not an upgrade path.
The trusted operations owner must install the exact independently reviewed
shared receiver via the existing protected host provisioning path. Enabling
the selector afterward is a separate operation. No caller permissions,
credentials, application databases or workflow triggers change.
