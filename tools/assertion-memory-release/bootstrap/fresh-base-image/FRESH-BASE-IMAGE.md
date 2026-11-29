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
