# One-call Base TEST Compose kit

This bundle targets the existing isolated craft-portainer-base-test project.
Deploy manifests are separate review inputs for protected main. The image is
the attested immutable Base 9.1.32 digest. The runtime Compose publishes no
ports and uses the existing private runtime input paths.

For static validation use the existing protected input paths with:

    PORTAINER_TEST_PRODUCT=base docker compose -f compose.base-test-one-call.yaml config --quiet

The kit fixes the project, service aliases and provisioning product to Base.
An unset selector defaults to base; any explicit value other than base is
rejected by Compose while loading the project, before a service can start.
A future product uses a separate catalog entry and Compose project.

The same Compose entry point accepts up -d --no-build --pull never
after deployment acceptance. The Base TEST release transport is direct SSH
from the protected GitHub Actions environment to the dedicated VM receiver.
It uses the existing input JSON, engine data directory and protected TLS
directory through PORTAINER_TEST_INPUT, PORTAINER_TEST_ENGINE_DIR and
PORTAINER_TEST_TLS_DIR. The archived MATCH A key and runtime files remain in
place on the VM. Supply PORTAINER_TEST_SSH_LIB_DIR,
PORTAINER_TEST_SSH_HOST_KEY_FILE and PORTAINER_TEST_SSH_AUTHORIZED_KEY_FILE
as paths to those previously verified inputs. Keep the locally provisioned match-a/passwd, group, shadow
and CA files. This archive carries no secrets, keys or environment values.
Do not replace the installed bootstrap before comparing the staged version
and checking existing named-volume and image bindings.

The one-call kit assembles the private backend, the restricted Squid/DNS
egress, the read-only HTTPS listener and the MATCH A read-only SSH receiver.
It does not create a Portainer workload stack or enable a webhook write
route. Those remain stages of the existing accepted release workflow. 

A cold install requires an empty dedicated engine directory. Preflight
creates a root-owned mode-0600 project marker. Repeat runs require the same
marker. A nonempty legacy directory requires separately verified migration.
The Docker endpoint checks the pinned registry descriptor before access
policy updates. A missing workload is reported as pending release.
The existing release workflow performs image-layer pulls and stack acceptance.

## Direct SSH from protected GitHub Actions

- Set the installation DNS name in the protected Base TEST configuration.
  Keep the approved Ed25519 host pin and Base TEST-only client key in that
  environment. Never derive trust from an unverified network scan.
- The dedicated receiver uses TCP 22222. Its forced command restricts
  requests to Base TEST and disables shell, PTY, forwarding and passwords.
  The Compose kit validates listener and backend settings. Portainer stays
  private.
- The cloud security group is provider-specific. Apply the approved TCP
  22222 rule only to the target VM. The Compose project does not change
  provider ingress. Once provisioned, the existing protected release
  workflow handles each release without per-release setup.
- Require a successful pinned read-only preflight before enabling deployment,
  then verify the running image digest and application health in Actions.
