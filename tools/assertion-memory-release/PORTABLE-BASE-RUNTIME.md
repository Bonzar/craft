# Portable Base review (no rollout)
Executable from the installed Base package's version directory using its release interpreter: `<artifact>/venv/bin/python -m prototypes.assertion_memory.portable_runtime`. One foreground supervisor child, no separate Graph binary. Do not rely on inherited Python paths. Uvicorn binds private MCP and owner Graph to distinct 127.0.0.1 ports; public HTTPS termination and static Visual remain the release installer's concerns.
 
Inject ASSERTION_RUNTIME_CONFIG as a path to a trusted local JSON object:
```json
{"stage":"test","state_directory":"/var/lib/base-instance-a","public_origin":"https://instance-a.example","browser_port":8891,"private_port":8893,"service":{"provider":"none"}}
```
Use an independent service identity/state/path/ports/origin/credentials for each instance. The supervisor ensures the state parent exists and deployment and rollback stop the current writer before starting the new one. The service creates a mode 0700 state directory if absent, and owns its process-lock. Never run a legacy writer on the same state.
* ASSERTION_RUNTIME_RELEASE = immutable Base version display identity (e.g. assertion-memory-v6.0.0).
* ASSERTION_RUNTIME_GENERATION = admitted archive digest, 64 lowercase hex.
* ASSERTION_RUNTIME_PRIVATE_TOKEN = same existing canonical UUID format. Inject through the platform's protected secret mechanism; never embed literal values in the unit/archive/log. It is removed from the environment before model processes start.
* ASSERTION_RUNTIME_OWNER_PASSWORD = protected first-owner credential (12+), not needed on restart. The regular owner store hashes its credential and retains sessions, and is separate auth state from the one application DB. Existing owner credentials aren't rotated by this entrypoint.
* stage is the existing target label in queue status and graph-node mutation capabilities, and in stage-bound owner operation confirmation (including ОЧИСТИТЬ TEST/PROD). It does not pick the destination or turn on features. All authoritative paths derive from state_directory. Both instances run identical bytes.

Ingress: browser upstream forwards exact existing browser paths, original public host/Origin/cookie, and proof headers unchanged; Base still enforces approved origin, cookie, existing owner CSRF/proof rules, and drops non-browser routes on its browser socket. Private MCP remains separate. This proves native Graph/queue/capability/Graph-v1 finite polling and private authenticated MCP; **not** authenticated Mac neutral capture / hosted Sites relay / device enrollment on this new launcher. Existing legacy launcher has a host-specific private neutral binding. Its old authority/routes cannot simply be assumed to work on portable startup. No claim about replacing existing DBs, gateways, migrations, production launch or model provisioning.

Local behavioral fixture: `python -m prototypes.assertion_memory.test_portable_runtime_smoke`. Uses anonymous Graph rejection, authenticated same-origin session/ready empty Graph, finite polling, wrong-origin refusal, queue projection and key-guarded MCP tools catalog, on fresh-then-restart of two distinct synthetic installations. Tested on already installed Python dependencies using actual localhost sockets, not a clean OS installer run. Build script includes newly tracked production Python modules and deliberately excludes the smoke test.
