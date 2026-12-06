# Base OCI image

Release Please publishes the Base artifact at
`ghcr.io/bonzar/assertion-memory@sha256:<digest>` after its release PR
is merged. The release receipt records the source commit and OCI digest.
Use that digest to deploy a specific version. The public `latest` alias is
for discovery of the newest verified release pair.

Supply Base runtime configuration, credentials and a writable state
volume at runtime. The image contains application code and dependencies.
It does not include live instance configuration or user databases.
The Browser API and MCP listeners retain their existing loopback policy.
