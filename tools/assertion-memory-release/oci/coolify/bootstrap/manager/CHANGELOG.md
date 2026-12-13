# Changelog

## [1.12.3](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.12.2...craft-platform-manager-v1.12.3) (2026-12-13)


### Bug Fixes

* **base:** mount staged PG77 TEST settings at cutover ([bd492d6](https://github.com/Bonzar/craft/commit/bd492d6d1950d5a13afc957cea89994996a92078))
* **base:** provision signed PostgreSQL TEST handoff ([b206d87](https://github.com/Bonzar/craft/commit/b206d8753aadce7db50045363b07e1051b642907))
* **base:** run hosted Base TEST on PostgreSQL ([74ed6d7](https://github.com/Bonzar/craft/commit/74ed6d75d8e96a45a6efc84455fba84a5b495fa5))

## [1.12.2](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.12.1...craft-platform-manager-v1.12.2) (2026-12-12)


### Bug Fixes

* **manager:** require a prebuilt image and ship host build cache policy ([#698](https://github.com/Bonzar/craft/issues/698)) ([14bb124](https://github.com/Bonzar/craft/commit/14bb12412328f8a0d8e824c42f84db102c4075dd))
* **manager:** use native private cache collection semantics ([#700](https://github.com/Bonzar/craft/issues/700)) ([525c32d](https://github.com/Bonzar/craft/commit/525c32d7520762394b07fe00182ff4ae3995789d))

## [1.12.1](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.12.0...craft-platform-manager-v1.12.1) (2026-12-12)


### Bug Fixes

* **manager:** preserve acknowledged native turns ([#694](https://github.com/Bonzar/craft/issues/694)) ([b30906c](https://github.com/Bonzar/craft/commit/b30906cf7efe8d21ba8a5b23afd2609669dd390f))

## [1.12.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.11.1...craft-platform-manager-v1.12.0) (2026-12-11)


### Features

* **manager:** support explicit Sites ingress bindings ([#671](https://github.com/Bonzar/craft/issues/671)) ([3870734](https://github.com/Bonzar/craft/commit/387073439b867de26390f7750709a9286c63d0fb))

## [1.11.1](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.11.0...craft-platform-manager-v1.11.1) (2026-12-10)


### Bug Fixes

* **manager:** preserve Gateway reply routing on rollout and rollback ([#647](https://github.com/Bonzar/craft/issues/647)) ([9b28781](https://github.com/Bonzar/craft/commit/9b28781206e72c7d912516ef14f884b01f996945))

## [1.11.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.10.5...craft-platform-manager-v1.11.0) (2026-12-10)


### Features

* **manager:** ship both native Codex gateways in the shared Manager release ([#645](https://github.com/Bonzar/craft/issues/645)) ([b419781](https://github.com/Bonzar/craft/commit/b4197817f415990ec48dd10c22097266215ba8ec))

## [1.10.5](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.10.4...craft-platform-manager-v1.10.5) (2026-12-10)


### Bug Fixes

* **manager:** preflight TEST gateway permissions and recover known restart backoff ([#643](https://github.com/Bonzar/craft/issues/643)) ([fcf370d](https://github.com/Bonzar/craft/commit/fcf370d26dd7a5f7de9b9da33b453db5cf65d145))

## [1.10.4](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.10.3...craft-platform-manager-v1.10.4) (2026-12-10)


### Bug Fixes

* **manager:** use protected preverified TEST gate release handoff ([#641](https://github.com/Bonzar/craft/issues/641)) ([291c6d4](https://github.com/Bonzar/craft/commit/291c6d41f6f04fd1eeba4a3620336e730516e9fa))

## [1.10.3](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.10.2...craft-platform-manager-v1.10.3) (2026-12-10)


### Bug Fixes

* **manager:** initialize cold TEST rollback journal after exact authorization ([31172ec](https://github.com/Bonzar/craft/commit/31172ec3fed10de4193ee8473d986e2a7e1d8325))

## [1.10.2](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.10.1...craft-platform-manager-v1.10.2) (2026-12-10)


### Bug Fixes

* **manager:** guard the first cold TEST native gateway handoff ([2caf199](https://github.com/Bonzar/craft/commit/2caf199ec5501b759c0fd63b6bf4fb4c1da0dc2d))

## [1.10.1](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.10.0...craft-platform-manager-v1.10.1) (2026-12-10)


### Bug Fixes

* **manager:** ship the read-only TEST gate planner dependency closure ([22817bb](https://github.com/Bonzar/craft/commit/22817bb0da750888baef93f2cd8d9d8f1f1e9590))

## [1.10.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.9.3...craft-platform-manager-v1.10.0) (2026-12-10)


### Features

* **manager:** sign optional TEST gate capsule and add read-only host preflight ([#631](https://github.com/Bonzar/craft/issues/631)) ([3defc19](https://github.com/Bonzar/craft/commit/3defc19e5bec9d5a848e154b90c6181c77076a6a))


### Bug Fixes

* **manager:** document the exact TEST gateway release and read-only plan ([c9aae9e](https://github.com/Bonzar/craft/commit/c9aae9eb677c30705c8fbdc0d9aaa0d4bd364eb2))

## [1.9.3](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.9.2...craft-platform-manager-v1.9.3) (2026-12-09)


### Bug Fixes

* **manager:** preserve private gateway return routes with VLESS ([c12fbc9](https://github.com/Bonzar/craft/commit/c12fbc9ce9f14f299ce68a02ad167b1d6710eeb9))

## [1.9.2](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.9.1...craft-platform-manager-v1.9.2) (2026-12-09)


### Bug Fixes

* **base:** restore scoped hosted Sites ingress in Docker ([#596](https://github.com/Bonzar/craft/issues/596)) ([152fc48](https://github.com/Bonzar/craft/commit/152fc48aa5c8410cba5778cfda55f8228c28735b))

## [1.9.1](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.9.0...craft-platform-manager-v1.9.1) (2026-12-09)


### Bug Fixes

* **manager:** expire stale owner cookies on Visual TEST landing ([#593](https://github.com/Bonzar/craft/issues/593)) ([dd2f80e](https://github.com/Bonzar/craft/commit/dd2f80ecd7f9d3be7239f54b32f2d9d6d2cbb538))

## [1.9.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.8.2...craft-platform-manager-v1.9.0) (2026-12-08)


### Features

* **manager:** allow an isolated private Visual PROD gateway ([0a57b95](https://github.com/Bonzar/craft/commit/0a57b95542fa2dd1412413e69d437b11332ccabd))

## [1.8.2](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.8.1...craft-platform-manager-v1.8.2) (2026-12-08)


### Bug Fixes

* **manager:** forward only browser headers from Visual TEST gateway ([f4e9bff](https://github.com/Bonzar/craft/commit/f4e9bff1038ffbf1c456162761e852e69ec04460))
* **manager:** separate TEST gateway TLS and browser hosts ([e39e693](https://github.com/Bonzar/craft/commit/e39e69373ef3b07e609c8334a4cf67e8912a3e46))

## [1.8.1](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.8.0...craft-platform-manager-v1.8.1) (2026-12-08)


### Bug Fixes

* **manager:** add a guarded private Visual TEST gateway origin ([58dbb34](https://github.com/Bonzar/craft/commit/58dbb34fb6edeb7213df27a002e6ab2151135c18))

## [1.8.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.7.2...craft-platform-manager-v1.8.0) (2026-12-08)


### Features

* **manager:** add isolated opt-in Portainer production lane ([0a9d594](https://github.com/Bonzar/craft/commit/0a9d59485409adbcefcc52ca4869d6f60a10b5cf))

## [1.7.2](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.7.1...craft-platform-manager-v1.7.2) (2026-12-08)


### Bug Fixes

* **manager:** allow slow Portainer repository clones to finish ([1ee2efb](https://github.com/Bonzar/craft/commit/1ee2efb5c52f573f840cbea65fd6236153076e05))

## [1.7.1](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.7.0...craft-platform-manager-v1.7.1) (2026-12-08)


### Bug Fixes

* **manager:** opt into an exact Docker Hub cache for TEST ([396ed25](https://github.com/Bonzar/craft/commit/396ed256b4ee5f278aab4dee409299cbc3cfcab2))

## [1.7.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.6.1...craft-platform-manager-v1.7.0) (2026-12-08)


### Features

* **manager:** bootstrap the private TEST browser lane ([02ae5aa](https://github.com/Bonzar/craft/commit/02ae5aa94134db5c7a984a41da64555bfc2f5d93))

## [1.6.1](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.6.0...craft-platform-manager-v1.6.1) (2026-12-08)


### Bug Fixes

* **manager:** preserve Portainer DNS across Docker restarts ([0864ba9](https://github.com/Bonzar/craft/commit/0864ba9605ac0a923dd31a8880a46dcb41620e68))

## [1.6.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.5.0...craft-platform-manager-v1.6.0) (2026-12-08)


### Features

* **infra:** publish signed manager releases through Release Please ([#553](https://github.com/Bonzar/craft/issues/553)) ([a952bf1](https://github.com/Bonzar/craft/commit/a952bf1d4a1b25f44e99e5d5f4b8769cbe7fcc77))
* **infra:** route manager egress through opt-in VLESS ([#552](https://github.com/Bonzar/craft/issues/552)) ([b7f4bc2](https://github.com/Bonzar/craft/commit/b7f4bc2e9547af5e30240c8c606120437365a4ab))


### Bug Fixes

* **manager:** admit release publication from verified main push ([#557](https://github.com/Bonzar/craft/issues/557)) ([63f8c60](https://github.com/Bonzar/craft/commit/63f8c609a690004b505936e5f333a7962b301703))
* **manager:** publish from the protected base branch context ([#555](https://github.com/Bonzar/craft/issues/555)) ([58f335d](https://github.com/Bonzar/craft/commit/58f335dcc7085e8b5e204f9e277fc2e51291c83b))

## [1.5.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.4.0...craft-platform-manager-v1.5.0) (2026-12-08)


### Features

* **infra:** publish signed manager releases through Release Please ([#553](https://github.com/Bonzar/craft/issues/553)) ([a952bf1](https://github.com/Bonzar/craft/commit/a952bf1d4a1b25f44e99e5d5f4b8769cbe7fcc77))
* **infra:** route manager egress through opt-in VLESS ([#552](https://github.com/Bonzar/craft/issues/552)) ([b7f4bc2](https://github.com/Bonzar/craft/commit/b7f4bc2e9547af5e30240c8c606120437365a4ab))


### Bug Fixes

* **manager:** admit release publication from verified main push ([#557](https://github.com/Bonzar/craft/issues/557)) ([63f8c60](https://github.com/Bonzar/craft/commit/63f8c609a690004b505936e5f333a7962b301703))
* **manager:** publish from the protected base branch context ([#555](https://github.com/Bonzar/craft/issues/555)) ([58f335d](https://github.com/Bonzar/craft/commit/58f335dcc7085e8b5e204f9e277fc2e51291c83b))

## [1.4.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.3.0...craft-platform-manager-v1.4.0) (2026-12-08)


### Features

* **infra:** publish signed manager releases through Release Please ([#553](https://github.com/Bonzar/craft/issues/553)) ([a952bf1](https://github.com/Bonzar/craft/commit/a952bf1d4a1b25f44e99e5d5f4b8769cbe7fcc77))
* **infra:** route manager egress through opt-in VLESS ([#552](https://github.com/Bonzar/craft/issues/552)) ([b7f4bc2](https://github.com/Bonzar/craft/commit/b7f4bc2e9547af5e30240c8c606120437365a4ab))


### Bug Fixes

* **manager:** admit release publication from verified main push ([#557](https://github.com/Bonzar/craft/issues/557)) ([63f8c60](https://github.com/Bonzar/craft/commit/63f8c609a690004b505936e5f333a7962b301703))
* **manager:** publish from the protected base branch context ([#555](https://github.com/Bonzar/craft/issues/555)) ([58f335d](https://github.com/Bonzar/craft/commit/58f335dcc7085e8b5e204f9e277fc2e51291c83b))

## [1.3.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.2.0...craft-platform-manager-v1.3.0) (2026-12-08)


### Features

* **infra:** publish signed manager releases through Release Please ([#553](https://github.com/Bonzar/craft/issues/553)) ([a952bf1](https://github.com/Bonzar/craft/commit/a952bf1d4a1b25f44e99e5d5f4b8769cbe7fcc77))
* **infra:** route manager egress through opt-in VLESS ([#552](https://github.com/Bonzar/craft/issues/552)) ([b7f4bc2](https://github.com/Bonzar/craft/commit/b7f4bc2e9547af5e30240c8c606120437365a4ab))


### Bug Fixes

* **manager:** admit release publication from verified main push ([#557](https://github.com/Bonzar/craft/issues/557)) ([63f8c60](https://github.com/Bonzar/craft/commit/63f8c609a690004b505936e5f333a7962b301703))
* **manager:** publish from the protected base branch context ([#555](https://github.com/Bonzar/craft/issues/555)) ([58f335d](https://github.com/Bonzar/craft/commit/58f335dcc7085e8b5e204f9e277fc2e51291c83b))

## [1.2.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.1.0...craft-platform-manager-v1.2.0) (2026-12-08)


### Features

* **infra:** publish signed manager releases through Release Please ([#553](https://github.com/Bonzar/craft/issues/553)) ([a952bf1](https://github.com/Bonzar/craft/commit/a952bf1d4a1b25f44e99e5d5f4b8769cbe7fcc77))
* **infra:** route manager egress through opt-in VLESS ([#552](https://github.com/Bonzar/craft/issues/552)) ([b7f4bc2](https://github.com/Bonzar/craft/commit/b7f4bc2e9547af5e30240c8c606120437365a4ab))


### Bug Fixes

* **manager:** admit release publication from verified main push ([#557](https://github.com/Bonzar/craft/issues/557)) ([63f8c60](https://github.com/Bonzar/craft/commit/63f8c609a690004b505936e5f333a7962b301703))
* **manager:** publish from the protected base branch context ([#555](https://github.com/Bonzar/craft/issues/555)) ([58f335d](https://github.com/Bonzar/craft/commit/58f335dcc7085e8b5e204f9e277fc2e51291c83b))

## [1.1.0](https://github.com/Bonzar/craft/compare/craft-platform-manager-v1.0.0...craft-platform-manager-v1.1.0) (2026-12-08)


### Features

* **infra:** publish signed manager releases through Release Please ([#553](https://github.com/Bonzar/craft/issues/553)) ([a952bf1](https://github.com/Bonzar/craft/commit/a952bf1d4a1b25f44e99e5d5f4b8769cbe7fcc77))
* **infra:** route manager egress through opt-in VLESS ([#552](https://github.com/Bonzar/craft/issues/552)) ([b7f4bc2](https://github.com/Bonzar/craft/commit/b7f4bc2e9547af5e30240c8c606120437365a4ab))


### Bug Fixes

* **manager:** publish from the protected base branch context ([#555](https://github.com/Bonzar/craft/issues/555)) ([58f335d](https://github.com/Bonzar/craft/commit/58f335dcc7085e8b5e204f9e277fc2e51291c83b))

## 1.0.0 (2026-12-08)


### Features

* **infra:** publish signed manager releases through Release Please ([#553](https://github.com/Bonzar/craft/issues/553)) ([a952bf1](https://github.com/Bonzar/craft/commit/a952bf1d4a1b25f44e99e5d5f4b8769cbe7fcc77))
* **infra:** route manager egress through opt-in VLESS ([#552](https://github.com/Bonzar/craft/issues/552)) ([b7f4bc2](https://github.com/Bonzar/craft/commit/b7f4bc2e9547af5e30240c8c606120437365a4ab))
