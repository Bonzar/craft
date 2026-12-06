# Docker lifecycle adapter, isolated candidate

The existing receiver owns authentication, provenance, OIDC, approvals, and the
receipt. `DockerHook` implements the lifecycle behind the verified transaction.
It runs no SSH listener, accepts no remote commands, and installs no privilege
grant. The candidate is a local controller hook, not a commissioned receiver.

Base uses `base_payload.deploy` with the regular transactional hook path, not
the non-transactional simple launcher. Visual uses the configured signature
receiver and common release transaction with the ordinary Visual pointer check
and the Docker hook. The existing release lock, manifest, paths, atomic current
pointer, journal and rollback remain in place. The Docker hook stops the prior
container before starting a different digest, does not restart an already
running identical digest, and performs internal HTTP health. Docker uses a
pinned local image ID, no socket inside containers, no published port, no
network, nonroot UID, all capabilities dropped, read-only rootfs and separate
state per lane.

`smoke.py` is a root-run isolated acceptance fixture, not a production install:

```sh
export PYTHONPATH="$PWD/tools/assertion-memory-release:$PWD/tools/assertion-memory-visual"
sudo --preserve-env=PYTHONPATH python3 tools/assertion-memory-release/docker-adapter/smoke.py \
  'sha256:<validated-local-base-runtime-image-id>' \
  /path/to/exact-main-qa.tar.gz cbde1882bfd05423d022020b27872141cdedab58
```

Run this only from a trusted root-owned staging tree. The image must already
provide Docker-ready Python 3.12 and the verified Base dependencies at
`/kit/deps`. The manifest is checked by the original receiver code. The fixture
adds clearly synthetic Base tags, generates ephemeral Visual signing keys, and
releases the temporary containers on exit. No production records or profiles
are mounted. Base uses provider none. The test proves local Base session,
queue capability, MCP auth and Visual origin auth/current. The Visual smoke
uses the configured signature check with a fixture key. Real GitHub OIDC and
approvals are not simulated as live admission.

To commission, review a fixed root broker linked to the existing nonroot
receiver without granting Docker CLI/socket or arbitrary path/argv access. Bind
both canonical scopes, permissions, and the existing PROD forward/pending
witness without weakening it. The fixture does not exercise the live forward
authorization, Visual runtime companion deployment, Sites/Gateway ingress,
worker network, persistent service recovery across host restart, or canonical
receiver installation. Release automation and public refs remain unchanged.

## Privilege-boundary fixture

`Broker` binds one root-owned Unix socket to one scope, checks SO_PEERCRED,
and delegates the original frame to the existing receiver parser. The
unprivileged forwarding command has no shell or Docker access. It only
accepts the fixed Base command for its selected lane or a matching Visual lane command.
For Visual, the broker invokes the unchanged configured receiver with its
original SSH signature verification and the common archive transaction.
For Base TEST, the broker invokes the unchanged pinned-wrapper OIDC gate,
with its own protected SQLite nonce ledger, and the original archive
transaction. No authentication result supplied by the nonroot process
authorizes deployment. The fixture uses a locally generated signing issuer,
and never changes the configured live issuer.

`broker_smoke.py` tests both Visual scopes. `base_broker_smoke.py` tests
Base TEST. Base PROD has an isolated fixture and remains uncommissioned. Its separate forward-only and one-use PROD approval broker must be
integrated and tested before enabling any production deployment. Do not add
this dispatcher to authorized_keys, sudoers, or a persistent service based
solely on the fixture.

### Base PROD fixture

`base_prod_broker_smoke.py` uses the fixed `configured-prod-receive` frontend
as a non-root fixture user, the stock pinned-wrapper PROD gate with a disposable
RSA issuer and SQLite ledger, and the stock authorized writer with the Docker
hook. It checks authorization, denial, replay, idempotent activation with fresh
authorization, readiness failure and rollback, and the original receipt schema.
Its authorizer runs over an isolated socketpair with the fixture root as peer.
This does not attest GitHub approval, real issuer trust, SSH forced-command
installation, or the separate forward-only production recovery path.
