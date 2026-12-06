# Visual OCI image

Release Please publishes the Visual bundle at
`ghcr.io/bonzar/assertion-memory-visual@sha256:<digest>` after its release
PR is merged. The release receipt records the source commit and OCI
digest. Deploy by digest to retain the same artifacts during replay.
The public `latest` alias tracks the newest verified release pair.

Provide the environment selection and asset-origin credential at runtime.
The image contains the versioned Visual assets and the origin server.
Publication does not change the Visual gateway or its authorization.
