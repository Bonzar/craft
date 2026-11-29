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
`launch` argument vector, never a command supplied by GitHub or the archive.
The working directory is the physical installed release. Keep data, runtime
configuration, interpreter/dependencies and secrets outside managed releases.
For Base 9 the actual application command is the trusted Python interpreter
with `-m prototypes.assertion_memory.portable_runtime`; the existing process
supervisor must supply its instance settings, secrets and exact release
identity. The runtime generation input is the inner tar archive SHA, not the
GitHub transport ZIP SHA. Existing unconfigured installations are unchanged.

No application readiness check, journal or automatic rollback is added to
this path. GitHub admission, safe unpack and the per-instance deploy lock
are unchanged. This change does not install or configure any environment.
