# Base release

The existing protected GitHub receiver chooses an authenticated, already unpacked
Base assembly (with integrated Graph) and the configured destination. The apply
command is the same for every destination and for selecting an older release:

```sh
python3 replace_base.py --instance /private/base-instance --artifact /private/unpacked-assembly
```

Only the dedicated `app/` subdirectory is replaced. Keep the database, secrets,
configuration, and other persistent data outside it. The host-owned
`release.json` in the instance directory supplies one `launch` argument list
for the ordinary Base service. It is never read from the artifact. This command
does not download, authenticate, or unpack GitHub artifacts; the existing
GitHub protection remains the caller’s responsibility. Do not expose this
entrypoint as an unrestricted remote command.

No health check, activation journal, automatic retry/restore, or special
rollback command. An explicit rollback selects the previous integrated Base
assembly and runs the same command. Locally: `python3 -B -m unittest test_replace_base`.
