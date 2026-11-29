# Simple Base release

For an instance configured for the managed app directory, the ordinary
protected Base receiver admits and unpacks the chosen GitHub archive as before.
Under its existing deploy lock it removes only `app/`, copies the unpacked
assembly, and runs the exact configured Base launch command. TEST and PROD
use the same function. To roll back, select a previous integrated Base
assembly and repeat the ordinary release.

The trusted per-instance configuration is `simple-base-launch.json` in the
existing root-managed configuration directory. It supplies one absolute
`launch` argument vector, not a command provided by GitHub or the archive.
The command uses the managed application's `app/` as its working directory.
The operator must qualify that exact launcher and keep all database,
configuration and secret paths outside the managed directory. Existing
unconfigured installations retain their current release behavior.

No app readiness check, activation journal or automatic rollback is added
to the simple path. GitHub admission, archive verification and the existing
per-instance deploy lock are unchanged. No environment is configured by
this change.
