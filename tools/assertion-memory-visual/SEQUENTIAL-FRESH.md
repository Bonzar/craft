# Sequential fresh host (source draft; not installed)

Use the existing independent Base then packed Visual release workflows, each
with its own tested immutable artifact and protection. Verify the ordinary
HTTPS owner experience after both TEST releases, before either PROD release.
This is not an atomic cross-product transaction.

Fresh provisioning supplies the fixed receiver configuration and services,
not the application archives. Base's reference is
`tools/assertion-memory-qa/vm/provision-test.sh` and the installed root-owned
`service-hook.sh` used by `base_payload.deploy`; retain the corresponding
approved PROD provisioning independently. Visual's reference is
`configured-host/PROVISION.md` and `runtime_host.HOST_SCOPE`. A trusted fresh
host starts with the fixed Visual service stopped and neither current pointer,
the receiver-owned lock and two prepared stores, and retention off until the
first committed build. Keep ordinary credentials and HTTPS routing out of
release artifacts.

A trusted fixed host adapter alone may pass `stop_and_verify` to
`runtime_joint.activate_verified`. This callback must stop and attest only
the existing configured Visual unit, return True only when stopped, and
have no caller-selected argv, unit, or scope. The current installed
`runtime-test-restart.py` contract is zero-argument and only restarts that
unit. This draft intentionally does not extend sudo, change its meaning, or
wire the production receiver to a mock/no-op stop callback. Provider
provisioning must already own or explicitly review the exact scoped inverse
before this optional source can become active. Existing update holders
continue unchanged without the callback.
