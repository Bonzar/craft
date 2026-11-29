# Fresh-only existing Base receiver binding (review candidate)

The image owner installs the code and rendered files, not an archive or CI
actor. Use the current fixed Base receiver, existing deploy UID/lock, and
existing user systemd manager. Place the root-owned non-writable
base_image_hook.py, portable-base-image.json and service-hook.sh in the
configured Base policy location, and install the rendered unit in the fixed
user manager's trusted unit path. The root-reviewed image must ensure no
legacy writer exists on this new state. Provide the ordinary trusted
dependency pins and wheel files, runtime settings/secret file references and
a separate persistent state directory. Neither the generated definition nor
the controller contains secret values.

The existing receiver first validates manifest, signed intent and release
shape, then calls prepare under its lock. It flips current under the same
lock and invokes restart/smoke. A failed first start removes current and calls
stop; an already commissioned future update uses restore/smoke on its exact
predecessor. The unit injects the release tag and generation from the physical
selected release at process start. No broad privilege is required because
it controls the existing receiver UID's user manager only.

This is not installed nor verified against stock Linux systemd yet.

Before replacing or enabling any hook or unit, the trusted image owner
provisions only the inert rendered declaration, existing deployment lock
and empty releases directory, and the managed EnvironmentFile (root-owned,
mode 0640, service primary group). Then run the renderer with the exact
declaration and `--commission`. It refuses existing current, pending
activation, or any existing release while holding the receiver lock, and
writes the immutable root-owned binding exactly once. If it fails, do not
install the generated hook or unit. At runtime the fixed hook and launcher
require the binding to match the configured root and lock inodes and
recheck file ownership/mode and protected ancestry without opening the
EnvironmentFile. The marker is lane-scoped, not version-scoped: approved
releases continue to change current under the same existing receiver lock.
If the lane root or lock is replaced, stop and review; do not re-commission
an existing lane.
