# Fresh-machine release bootstrap input contract

Provisioning owns the Linux host, service identity, writable persistent state
directories, the preauthorized release controller and credential mounts. An
application release owns the package and its launch entrypoint. Both environments
use the same application bytes and input shape; only mounted references, paths,
loopback destinations and the external HTTPS origin differ.

`base_config_ref` and `visual_config_ref` are mounted config-file paths. No one
should place secret contents in this declaration, CI, packaging logs or Git.
Gateway points at one stable HTTPS origin; Visual's upstream must match its
paired Base binding. Runtime entrypoint-to-input mapping is pending app-owner
review; no service manager or receiver deployment is enabled by this change.

Check the input contract: from this directory run
`python3 -B -m unittest -q test_inputs`. This does not read mounted refs or state.

## What is implemented

- `bind_pair.py` reuses the GitHub immutable original selection and provider
  download checks, verifies the Base ZIP/content and packed Visual
  ZIP/static/runtime relationship, and constructs one release identity.
  `assertion-release-portable-pair-review.yml` invokes it on protected main
  with a repository-provided read-only token. It is a digest-only review,
  not deployment authorization or a retention receipt.
- `install_pair.py` consumes independently admitted bytes and one complete
  reviewed offline wheel lock; an already existing release or state directory
  is not replaced. `update_pair.py` uses the checked-in native deployment lock,
  activation pointer and recovery journal, holding the old pair until the
  fixed supervisor's single HTTP smoke completes.
- `supervisor_pair.py` selects only the journal-selected installed pair, uses
  Base's admitted tag and archive SHA, and runs the fixed launcher foreground.
  `deployment_templates.py` emits a hardened unit, fixed same-origin Nginx
  include and ingress destination manifest. `new_host.provision` consumes
  these exact names through the authorized provisioner and uses the same
  pair lock, journal, and release pointer for first installation and update.
  It does not provision an OS identity or grant an app signal or file-write
  authority. The fresh-machine platform must already own TLS and install
  the include into its dedicated HTTPS server.
- The paired private Base bridge is opt-in only from the trusted runtime JSON
  (`private_operations.release_layout: "paired"`, with existing fixed
  credentials/destinations and `release_root` pointing to the pair root).
  It checks the exact selected pair and Base archive identity, and rejects
  the previous worker once the pointer changes. The local synthetic
  machine-capture/Sites fixture exercises that path without live credentials.
  This does not independently approve any machine launch or host change.

## Exact hosted gap: no combined operation currently admitted

Configured TEST `configured_base_test_gate.receive` permits only its
`challenge` and `deploy` frames, consumes a signed one-use authorization,
and sends only the authenticated revision and single archive SHA to the
Base deploy callback. Configured PROD's forced entry and scoped authorizer
likewise accept their existing Base contract and single target. Visual
`runtime_receive.receive` only accepts its exact
`deploy-visual-runtime (test|prod) REVISION` operation and verified Visual
bytes. None authenticates a Base plus Visual pair, or grants authority to
call `update_pair.update`. Do not encode one payload in the other's frame,
reuse a single-app proof as pair approval, or reuse the review job's output
as authority.

On a new machine, the independently reviewed provisioning controller must
first bind an existing narrow acceptor to the fixed pair operation: compare
both immutable producer and archive identities against a single approved
transaction and lane, verify the offline wheel-lock digest, and seal the same
pair receipt for both controlled release stages. Still use the ordinary
configured authentication and same-TEST-artifact promotion model. Call the
fixed update function directly only after admission; no general command or
shell dispatch. The active supervisor selection remains scoped to that
machine's existing service account and mounted credential references. This
patch intentionally installs no receiver, modifies no signing key/pin, and
provides no route to contact a live endpoint.

## Local verification

Run from the repository:
```sh
PYTHONPATH=tools/assertion-memory-release:tools/assertion-memory-visual \
  python3 -B -m unittest discover -s tools/assertion-memory-release/bootstrap -p 'test_*.py'
```

For the production-entrypoint rehearsal, apply the exact coordinated app
patches into a disposable Git checkout first. Canonically build two local
tagged Base packages plus Visual static and correspondingly bound packed
runtime. Use a new controller root and external synthetic persistent state;
materialize reviewed wheels by exact hash before using the no-index installer.
Start the old pair, run the single loopback HTTP proof for Base
`/api/v1/health` and Visual `/visual/`, then stage/start the new pair. Force a
failed result after the candidate check and verify the same real HTTP check
on the restored pair, previous `current` identity, no activation journal and
the same synthetic DB inode. A local mock provider may test original ZIP
admission; it never proves a hosted authorization receipt.
