# Portable Base: reuse the private Mac/Sites authority (review only)
Supersedes the initial Base-only diff, which kept the old credential channels out.
Existing deployment authority: root-owned private-operations.json selector in /etc/assertion-release/{test,production}; strict lane-local bearer files under the configured release_root/state (existing names), immutable current pointer + manifest, lock file release_root/deploy.lock under service UID. No credentials are moved, created, or displayed. In code, this still calls the same private_host.factory, strict catalog proof, auth comparisons, machine resolver and effect lock. No raw reviewer output or provider echo.
 
Use the same runtime command and base settings as RUNTIME.md. For existing private authority add one optional placement object to the root-owned ASSERTION_RUNTIME_CONFIG JSON:
```json
"private_operations": {
  "release_root": "/example/installed/release-root",
  "authority_directory": "/example/managed/base-authority",
  "database_path": "/example/instance-state/memory.sqlite3",
  "owner_state_directory": "/example/instance-state/graph-state"
}
```
The deployment system renders these path references, not credentials. ASSERTION_RUNTIME_GENERATION is the admitted archive digest, not the computed wire identity. Loader checks the selected exact current SHA/digest/tag and real installed module path; the operation API and owner graph then use the same existing release-generation calculation. No parallel writer may remain. The portable owner Graph derives its authority from this same service and stops using the legacy TEST dashboard projection/pause carrier. Distinct graph auth, catalog/data secrets and private/owner HTTP boundaries are retained; only existing path-dependent legacy owner-projection/pause bridges are omitted from this mode. The upstream currently required by Mac and Sites must point to the private port with original URLs and auth unchanged; compatibility of actual ingress isn't a result here.
 
Evidence: real native process/loopback test 4/4 with no private selector (fresh and restart under two isolated layouts). Separate fixture via actual private_host factory + manifest checks + credential separation + deploy.lock (both protocol labels), as non-root substitutes ownership only of its synthetic selector; machine auth registered fictional stream, posted one batch containing two replicas, and Sites-scoped read reported exactly two stored events. Catalog cross-key rejected. No actual protected root-owned fixture/keys/current-pointer deployment with platform supervisor yet. Legacy auto_process_fresh_mac policy in existing factory/relay unchanged, including existing PROD-specific eligibility when explicitly selected; generic batch route verified same behavior both labels. The runtime itself performs no data migrations.

## Stock managed OCI machine intake

Managed TEST and PROD run the same OCI factory and native queue worker.
The lane is part of scope, release identity, route and registry validation,
not a review switch. There is no benchmark mode or separate queue. The
ordinary producer submits catalog-pinned register and capture_batch calls
to its own Base loopback. Both use the same release verification, protected
stage-local registry, owner prepare/commit, idempotent receipts and scheduler.
Sites read/effects credentials do not authorize a machine, and their presence
or absence does not determine whether machine intake is implemented. Public
Visual and existing Sites routes and credentials are unchanged.

The managed OCI factory atomically creates a complete empty registry under
its own private state on first launch; restart opens it without rewriting it.
An invalid/wrong-lane registry fails closed without replacement. No key, client,
fingerprint or proof is enrolled automatically. To admit a caller, an authorized
owner must use the existing device prepare/commit flow. Never copy enrollment
state or credentials between lanes. PROD reset policy is unchanged.

Existing non-OCI `private_operations` paths still retain their legacy
selector, distinct release trust and legacy effects behavior for upgrade and
rollback. They are not a second managed OCI mode. Do not transform legacy
static bearer credentials into owner-device enrollment on startup; migration
of a legacy caller is a separate owner-authorized enrollment into that
lane's stock authority. The older PROD-only fresh-Mac direct single-message
special case remains a compatibility path only for those old registrations;
new stock machine producers use native batches in either lane.

### Managed policy and connection-only settings

Managed Base keeps the verified shared policy for both lanes in the release:
external App Server, Codex source roles, gpt-6.2-sol, low effort, no configured
generation deadline or startup session/event filter, and the same owner queue
controls. The legacy standalone launcher keeps its own configuration contract.
No process setting can disable or narrow the managed queue; the existing
owner control and saved pause are not reset by deploying or editing JSON.

The managed `service` object can now consist only of
`capture_app_server_socket` and `capture_app_server_workdir`. They are
connection details, verified by the existing Manager layout. Keep existing
per-lane `stage`, origins, private/browser ports, browser service alias,
trusted state paths, and the protected, distinct Sites credential bindings.
Do not replace the machine grant store or copy any binding across lanes.

On the first normal release, leave mounted settings untouched: the loader
accepts the previous stock shape. For normal config cleanup, use
`managed_service_connections(old["service"])` from that exact signed release
in a trusted offline validation step. Replace only the service object in a
protected candidate; do not print or archive credentials. Prove complete
`Settings.load` equality with the unchanged candidate for each lane, plus
the normal Manager layout check. If a stored explicit model, effort,
deadline or other policy is not the verified stock value, the validator must
reject it; do not silently change or roll it out. Install the normalized file
only through the ordinary release/config mechanism. Until all rollback
targets accept the normalized schema, retain the original protected file for
rollback. Do not hand-edit active container settings.
