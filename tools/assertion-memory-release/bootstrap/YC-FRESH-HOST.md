# Dedicated fresh Yandex VM, v1

Apply on a clean image only. The infrastructure image owner supplies stock
cloud-init, systemd, Nginx with its normal conf.d include, Python, the
non-root service identity, writable pair-root parent and separate durable
state, and pre-mounted independent root-controlled controller code. The same
owner supplies destination-only runtime settings and secret file mounts out
of band: the seed has no secret values. TLS is already provisioned for the
declared hostname. This seed neither issues a cert nor creates resources.

From the pinned offline controller tree, render:

    PYTHONPATH=tools/assertion-memory-release python3 -B tools/assertion-memory-release/bootstrap/yc_fresh_cloud_config.py trusted-declaration.json > user-data

Declaration keys: `spec` (the exact deployment_templates.render schema),
`hostname`, `cert_file`, `key_file`, and `controller_pins` (absolute controller
file -> SHA256 mapping supplied by the image owner from the full reviewed
offline controller inventory, never generated from untrusted VM files).
Submit the output as the new dedicated VM's cloud-init user-data. Do not
apply to an existing/shared machine. The fixed boot action checks the supplied
pins and refuses existing service/site/pair paths before installing the two
stock configurations. Controller ancestors and mounts must be immutable to
the receiver/app identities; byte checks cannot establish that property.

The infrastructure controller must wait for successful cloud-init and the
fixed Nginx site, then call the already specified locked operation:
`activate_pair(binding, request, controller=authority, supervisor=supervisor,
fresh=fresh_context(trusted_spec))`. The provider uses the same reviewed
declaration and performs the existing independent Base and Visual admissions,
combined scope, durable one-use reservation, and PROD same-run TEST verification.
The config has no service-start command for the app; the admitted transaction
starts it via the bound stock-unit supervisor. Enabling the systemd unit makes
ordinary later host boot start only the installed current pair. No CI shell
command, app image, or external request controls the boot action.

The preexisting provider still needs to supply the fixed controller's real
admission/ledger callbacks and scoped systemd supervisor. This source does
not grant that authority, enroll a provider, or enable an older receiver.
External ingress before the first admitted pair can respond 502; it must not
be announced ready until the protected transaction's HTTP smoke passes.
