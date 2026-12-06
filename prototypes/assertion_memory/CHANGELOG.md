# Changelog

## [9.2.0](https://github.com/Bonzar/craft/compare/assertion-memory-v9.1.32...assertion-memory-v9.2.0) (2026-12-06)


### Features

* batch initial source generation within scoped queue runs ([925d64f](https://github.com/Bonzar/craft/commit/925d64fd8135cd2198d236a6a4c59e0ec033a81c))
* configure reviewer effort independently of writer ([65f75f5](https://github.com/Bonzar/craft/commit/65f75f5ea27c11ba0aeda6c1b9959af3a4e1a2d7))
* construct drafts for an exact group of queued messages ([85cb7fd](https://github.com/Bonzar/craft/commit/85cb7fda01faa88c1aaf7a3bac0b270013a1932f))
* process one queued message and its causal work with a local command ([8462458](https://github.com/Bonzar/craft/commit/8462458a66f1c7caa73470ec62619c441bb33741))
* select queue sessions for a single MCP processing run ([636f8f9](https://github.com/Bonzar/craft/commit/636f8f9b413636ee0c8aec5b5d3341c7a001797c))


### Bug Fixes

* bind known actors to each retained action ([e90c466](https://github.com/Bonzar/craft/commit/e90c466924024d35bdd8a033404d42cf8d919c9a))
* bound memory refresh and preserve verified source progress ([94cf304](https://github.com/Bonzar/craft/commit/94cf304a9b478a8208f0c743449ab63e6e31a1df))
* deliver complete prompts to cancellable model subprocesses ([8a32fe1](https://github.com/Bonzar/craft/commit/8a32fe1f340f91773c9cda624b8b92bf68d1e421))
* finalize cancellation before model startup without lane failure ([9aaf6c8](https://github.com/Bonzar/craft/commit/9aaf6c8f7ed36f59a60ed42719186d5e8b78d970))
* ground thought timing and preserve decision context ([e27d2e2](https://github.com/Bonzar/craft/commit/e27d2e2c32620ac80af067c266fa46588b557ba1))
* keep dependent refresh requests durable with publication ([889f058](https://github.com/Bonzar/craft/commit/889f0585c227ce6a5b6d9eb3d8538e5a35e48e6e))
* keep inherited reviewer effort out of rebuild identity ([93f5704](https://github.com/Bonzar/craft/commit/93f5704856174b03498adba81c70f5604f24ae9a))
* preserve evidence chronology during overview refresh ([5996f6a](https://github.com/Bonzar/craft/commit/5996f6ab489705bc9587afdaf2b4fef6fd6e2259))
* preserve source roles and scope through thought repair ([15a901c](https://github.com/Bonzar/craft/commit/15a901ce84e1ed82d1787a88319fcf839cba3e97))
* preserve underspecified source observations during review ([1a4c753](https://github.com/Bonzar/craft/commit/1a4c753e9acf0233e0324c03be79f62e1b05e66c))
* recover memory queries with partially supported answers ([05395df](https://github.com/Bonzar/craft/commit/05395df114ace0cc4e8bf1f6021e88ec9d49645d))
* **release:** document digest-pinned pulls for Base and Visual ([#528](https://github.com/Bonzar/craft/issues/528)) ([d0bee75](https://github.com/Bonzar/craft/commit/d0bee7589cf90429305856c5841a8776367c7396))
* **release:** document public OCI packaging for Base and Visual ([35df1c3](https://github.com/Bonzar/craft/commit/35df1c309e8f31fbca1482d0ff105c42ef7d1e8c))
* require explicit review and refresh decisions ([c20e387](https://github.com/Bonzar/craft/commit/c20e3876b75c28bfcc517b1bfa01ebda773ad950))
* resolve thought links before refresh and overview work ([90954b8](https://github.com/Bonzar/craft/commit/90954b81f7741d3ae23934d6bbdc8dc30ec0b124))
* retain chunk fallback when targeted source repair exceeds context ([ad8c099](https://github.com/Bonzar/craft/commit/ad8c099d6d8e9b2e86261aebe9a9db0665c3abf7))
* reuse scoped thoughts and preserve model retry prefixes ([5e270b1](https://github.com/Bonzar/craft/commit/5e270b1531840fefb12d92242dc8aed08cfd362b))
* share identical fragment text within exact source groups ([f868522](https://github.com/Bonzar/craft/commit/f868522fb217895cd2057c3171aafcd4d781cf79))
* terminate the owned model process group on cancellation ([8339fe0](https://github.com/Bonzar/craft/commit/8339fe068ddad3d61068a3ad38878e7a799ef9b0))
* use configured reviewer effort for the local worker ([59f64e3](https://github.com/Bonzar/craft/commit/59f64e39cc4e829b06c64af001a304b75ec853b2))
* verify thoughts against their original source passages ([da5b0d6](https://github.com/Bonzar/craft/commit/da5b0d6a2eb4194e521a9be36a7db2e398067ca5))

## [9.1.32](https://github.com/Bonzar/craft/compare/assertion-memory-v9.1.31...assertion-memory-v9.1.32) (2026-12-06)


### Bug Fixes

* **release:** document digest-pinned pulls for Base and Visual ([#528](https://github.com/Bonzar/craft/issues/528)) ([d0bee75](https://github.com/Bonzar/craft/commit/d0bee7589cf90429305856c5841a8776367c7396))
* **release:** document public OCI packaging for Base and Visual ([35df1c3](https://github.com/Bonzar/craft/commit/35df1c309e8f31fbca1482d0ff105c42ef7d1e8c))
