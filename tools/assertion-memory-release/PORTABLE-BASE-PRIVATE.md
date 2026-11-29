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
