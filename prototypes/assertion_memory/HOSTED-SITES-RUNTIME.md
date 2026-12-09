# Official Sites plugin with Docker Base

The Site and its plugin connection survive a VM move. The browser/Visual port
alone is not the plugin: Sites calls two release-owned POST paths on the same
environment's managed HTTPS gateway.

## Deployment inputs

- The same Base state volume and the same protected per-environment config.
  Never start two writers against it. Verify the volume and make a backup
  before copying it. Keep the original sites and gateway configuration
  available for rollback.
- The existing PROD Sites read and effects bearer keys, passed as
  `hosted_sites.read_token` and `hosted_sites.effects_token` in the mounted
  `settings.json`. They are distinct 64-character lowercase hex values.
  The file is owner-private, mounted read-only, and never stored in Git or
  embedded in the image. If a key has been lost, provision a fresh pair in both
  the exact existing Site environment and the Base instance before opening
  the routes. Never reuse TEST keys or the generic Base token.
- The existing gateway proof and TLS inputs for the private origin. Maintain
  TLS verification and a stable private DNS name when changing the backend
  address. Portainer and the generic Base MCP listener remain private.

## Bringing up another VM

1. Restore the protected runtime bundle and data volumes, and start the
   signed Docker setup with the documented manager command for the project.
   No GitHub or ChatGPT connection changes are needed for an existing gateway
   and plugin. The Docker configuration enables forwarding only when the
   instance explicitly opts in and uses the protected gateway ingress.
2. On a first installation, provision the two existing official gateway
   product routes once; on a move, point their existing private origin
   (preferably DNS) at the new VM. Do not add a wildcard or a general MCP
   route. POST `/memory-mcp-prod-tools` passes only the PROD read bearer
   header; POST `/memory-mcp-prod-effects` passes only the effects bearer.
   The gateway injects its independent origin proof; no cookies or general
   Authorization header are forwarded. Do not touch the Visual routes.
3. Before switching traffic, confirm no-key, wrong-key and cross-scope
   calls are denied; the read and effects tool catalogs agree on the exact
   release and generation with separate catalog hashes. Verify a native
   official-plugin read, then one synthetic capture and readback using the
   same stable message ID. Raw capture, processing and retrieval are separate
   checks. Do not mark the move complete on container health alone.

With `hosted_sites` absent, both routes stay off. The usual Base Docker
worker, SQLite data and Visual browser API remain unchanged.
