# Simple Base release

For a managed instance, the ordinary protected Base receiver admits and unpacks
the chosen GitHub assembly as before. Under its existing deploy lock it removes
only the current managed app directory and any previous copy of the selected
assembly, copies the unpacked app into `releases/<revision>-<archive SHA>`,
points `current` there, and runs the configured Base launch command. The
existing private controller requires this exact physical layout; no trust
checks were changed. TEST and PROD use the same operation. To roll back, select
an earlier integrated Base assembly and repeat the ordinary protected release.

The trusted per-instance configuration is `simple-base-launch.json` in the
existing root-managed configuration directory. It supplies one absolute
`supervisor` argument vector for the already authorized runtime supervisor.
It must submit the Base launch/restart and return promptly; never provide a
foreground app command. The receiver waits at most 30 seconds for that handoff,
not service readiness. The archive never supplies the command.
The working directory is the physical installed release. Keep data, runtime
configuration, interpreter/dependencies and secrets outside managed releases.
For Base 9 the supervisor's service definition starts the trusted Python
interpreter with `-B -m prototypes.assertion_memory.portable_runtime`. The
interpreter policy is essential: app code must not write bytecode into managed
releases. The supervisor, not the receiver, supplies instance settings,
secrets and exact release identity. Verify the installed manager and its
existing approved bounded handoff on each instance before configuring this;
changing a service definition or launch configuration is a separate operation. The runtime generation input is the inner tar archive SHA, not the
GitHub transport ZIP SHA. Existing unconfigured installations are unchanged.

No application readiness check, journal or automatic rollback is added to
this path. GitHub admission, safe unpack and the per-instance deploy lock
are unchanged. This change does not install or configure any environment.

## Existing installations

Both fixed receiver entrypoints import root-owned code from
`/etc/assertion-release/shared`. An ordinary app release never updates that
code. The source adoption helper's `--check` is read-only and can identify an
already installed package; its first-adoption `--apply` rejects a different
shared package. Do not use it as an in-place upgrade. The existing trusted
operations owner must stage and atomically publish a reviewed complete shared
receiver package (with exact current inverse and the same admission entrypoints)
under the established host-owned provisioning procedure before separately
setting the managed launch configuration. No GitHub workflow/operator gains a
host write capability here. Use ordinary protected TEST then the same built
archive on protected PROD only after that versioned receiver is installed.

Before deleting an old app copy, refuse mounted contents or files outside the
existing Base manifest and its managed runtime directory. This is deliberately
a deletion-scope check, not application readiness or rollback behavior.
