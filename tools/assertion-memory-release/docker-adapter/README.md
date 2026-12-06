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

Operators use the configured GitHub **Base Release** or **Visual Release**
workflow on main and select a published `tag`. Use the same workflow and the
same environment gates for an earlier tag. The release resolver verifies the
published tag and locates its original immutable build. If readiness fails,
the existing transaction retains or restores the previous ready release.

The isolated acceptance programs take a pinned fixture image with Base
dependencies at `/kit/deps`. Run them from a trusted root-owned staging tree.
They create synthetic archives and use disposable signing keys and state.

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

`base_broker_smoke.py` installs two Base fixture tags in descending order
through the same configured TEST gate and validates each receipt and active
digest. `broker_smoke.py` exercises two signed Visual archive versions across
each isolated lane. `base_prod_broker_smoke.py` exercises one separately
authorized PROD fixture install and validates its receipt. These runs do not
attest live GitHub approval, federation, SSH commissioning, or Sites ingress.
