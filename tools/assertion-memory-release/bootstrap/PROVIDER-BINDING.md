# Fixed paired operation: provider handoff, not currently admitted

This increment adds no service, environment, signer, IAM right, deploy command
or privileged shell. It cannot be called by the existing single-app wire as
a substitute for an authorized pair. Existing app workflows are unchanged.

The configured provider owns the following exact responsibilities:

- Resolve the already-verified Base and packed Visual originals through
  `bind_pair.bind`. Bind the exact artifact IDs, ZIP hashes, pair identity,
  lane, run and attempt into the one closed pair action. No network access
  or arbitrary command dispatch belongs inside `receiver_pair_port`.
- Before calling the stock update logic, independently verify current
  scoped Base and Visual approvals, plus an explicit combined approval. The
  existing credentials are not extended by composition. Bind a durable
  one-use reservation to the same identity.
- PROD must independently obtain the committed TEST result on the same
  workflow run and attempt for those exact bytes. No receipt accepted
  solely from the candidate, operator request, or return value.
- For first install, the provisioning owner publishes the fixed service
  and HTTPS template bundle from `deployment_templates.render`, in its
  already scoped directory. The app UID cannot write it. Then its fixed
  receiver must run `activate_pair(..., fresh=FreshHost(...))` as the app
  account against that exact independently owned and read-only bundle.
  The same protected receiver scope root then drives `new_host.provision`
  and the native journal. Updates use the same `activate_pair` without
  `fresh`. Certificates and Nginx include placement remain the scoped
  platform provisioner's responsibility, not the package's.
- The installed provider must itself seal the terminal receipt only after
  the exact managed activation/HTTP proof. If acknowledgement is lost,
  reconcile via the existing journal/controller; never re-spend authority.

Current configured Base TEST/PROD and packed Visual receivers authorize
their own single artifact and have no existing combined action or trusted
cross-account provisioning handoff. This port alone cannot wire them by
granting an existing caller more capabilities. A reviewed provider must
bind the closed operation, publication and same-run verifier before any
host use.

Verification:
```sh
PYTHONPATH=tools/assertion-memory-release:tools/assertion-memory-visual \
  python3 -B -m unittest discover -s tools/assertion-memory-release/bootstrap
```
The test-only adapters simulate provider authority and cross-account handoff;
they do not prove a hosted provider, actual app account, TLS or host setup.
