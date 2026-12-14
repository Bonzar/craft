# Changelog

## [9.3.3](https://github.com/Bonzar/craft/compare/assertion-memory-v9.3.2...assertion-memory-v9.3.3) (2026-12-14)


### Bug Fixes

* **base:** accept exact PostgreSQL 77 attested ledger ([64eb8e3](https://github.com/Bonzar/craft/commit/64eb8e35810dc027c67b5b00f05cffb3d36f5e8a))
* **base:** allow scoped owner corrections without a new semantic version ([#715](https://github.com/Bonzar/craft/issues/715)) ([9512948](https://github.com/Bonzar/craft/commit/9512948c38a9917725494a4872d5a5f618a7b583))
* **base:** expose scoped card correction eligibility ([#718](https://github.com/Bonzar/craft/issues/718)) ([f166141](https://github.com/Bonzar/craft/commit/f166141733290aff0abb6e51265efb787c2f1640))
* **base:** provision signed PostgreSQL TEST handoff ([b206d87](https://github.com/Bonzar/craft/commit/b206d8753aadce7db50045363b07e1051b642907))
* **base:** refresh dependent answers after scoped owner corrections ([#720](https://github.com/Bonzar/craft/issues/720)) ([530dadf](https://github.com/Bonzar/craft/commit/530dadf80e6c616355f34d13c42fbac71d9b3def))
* **base:** run hosted Base TEST on PostgreSQL ([74ed6d7](https://github.com/Bonzar/craft/commit/74ed6d75d8e96a45a6efc84455fba84a5b495fa5))
* **base:** support scoped Sites capture and source on PostgreSQL ([57b3198](https://github.com/Bonzar/craft/commit/57b3198c5c6b695b3ae9bebdfaf2cdac287e7d58))

## [9.3.2](https://github.com/Bonzar/craft/compare/assertion-memory-v9.3.1...assertion-memory-v9.3.2) (2026-12-13)


### Bug Fixes

* **base:** infer dates for contemporaneous events ([2bd8afd](https://github.com/Bonzar/craft/commit/2bd8afd9a39b9c6ec6433ae8cdb1e17341a498e0))
* **base:** wake queued work and parallelize independent batches ([260e0be](https://github.com/Bonzar/craft/commit/260e0be2c1243cd162ebc7669fdee7799b660d91))

## [9.3.1](https://github.com/Bonzar/craft/compare/assertion-memory-v9.3.0...assertion-memory-v9.3.1) (2026-12-13)


### Bug Fixes

* **base:** preserve producer source context separately ([#710](https://github.com/Bonzar/craft/issues/710)) ([1ff200f](https://github.com/Bonzar/craft/commit/1ff200f18f5e8f4578dffeba19e0d85cfe063b41))
* **base:** retain rejected source drafts as unverified ([#707](https://github.com/Bonzar/craft/issues/707)) ([0100378](https://github.com/Bonzar/craft/commit/0100378451b3865578fd6a3bc6949426a9531a3a))

## [9.3.0](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.22...assertion-memory-v9.3.0) (2026-12-12)


### Features

* **base:** expose existing batch intake to authenticated hosted writers ([#705](https://github.com/Bonzar/craft/issues/705)) ([39640ca](https://github.com/Bonzar/craft/commit/39640ca0b50259d0f71bed80438c77f4a9a430be))

## [9.2.22](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.21...assertion-memory-v9.2.22) (2026-12-12)


### Bug Fixes

* **base:** recheck the full recovered source group after a child rejection ([#701](https://github.com/Bonzar/craft/issues/701)) ([8c104fd](https://github.com/Bonzar/craft/commit/8c104fda0bc69525b56a8fb277ca3fe7fdec7e7c))

## [9.2.21](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.20...assertion-memory-v9.2.21) (2026-12-12)


### Bug Fixes

* **base:** preserve checked refinement history across capture batches ([ca58879](https://github.com/Bonzar/craft/commit/ca588797196afcf0bfef6e936c6a36382ac21816))
* **base:** require independent confirmation of repaired refinement pairs ([7c0eb5c](https://github.com/Bonzar/craft/commit/7c0eb5c83264b4e5c54ec215e43f2dc2b411adc0))

## [9.2.20](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.19...assertion-memory-v9.2.20) (2026-12-11)


### Bug Fixes

* **base:** revise grounded source after independent rejection ([#685](https://github.com/Bonzar/craft/issues/685)) ([ace7777](https://github.com/Bonzar/craft/commit/ace777794a304326dc87ffcd35de5992d33e8b31))

## [9.2.19](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.18...assertion-memory-v9.2.19) (2026-12-11)


### Bug Fixes

* **base:** check complete verified basis before native creation ([#683](https://github.com/Bonzar/craft/issues/683)) ([3e52364](https://github.com/Bonzar/craft/commit/3e52364e7979d94252bc21eac0fc0656565649ab))

## [9.2.18](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.17...assertion-memory-v9.2.18) (2026-12-11)


### Bug Fixes

* **base:** correlate batch assertion terminal diagnostics ([#681](https://github.com/Bonzar/craft/issues/681)) ([f13a5a3](https://github.com/Bonzar/craft/commit/f13a5a3c684e3e7abb18be752ea73fd5844be2b7))

## [9.2.17](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.16...assertion-memory-v9.2.17) (2026-12-11)


### Bug Fixes

* **base:** retain typed native batch failure reasons ([4257b8a](https://github.com/Bonzar/craft/commit/4257b8a4e776b4e0b3e688dc432641fdeec3f584))

## [9.2.16](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.15...assertion-memory-v9.2.16) (2026-12-11)


### Bug Fixes

* **base:** recover one reviewed blocked TEST source batch ([#676](https://github.com/Bonzar/craft/issues/676)) ([7f4f071](https://github.com/Bonzar/craft/commit/7f4f071c3e79571dee6dce8362a2279c23ec6f7c))

## [9.2.15](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.14...assertion-memory-v9.2.15) (2026-12-11)


### Bug Fixes

* **base:** drain background worker on durable owner pause ([#674](https://github.com/Bonzar/craft/issues/674)) ([979eb72](https://github.com/Bonzar/craft/commit/979eb7269c2cbcda08455fa8e433871467499fe1))

## [9.2.14](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.13...assertion-memory-v9.2.14) (2026-12-11)


### Bug Fixes

* **base:** use one native batch path in TEST and PROD ([#669](https://github.com/Bonzar/craft/issues/669)) ([a968c6a](https://github.com/Bonzar/craft/commit/a968c6a6e420739b2ec4587ee2466f79a7ca4dd4))

## [9.2.13](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.12...assertion-memory-v9.2.13) (2026-12-11)


### Bug Fixes

* **base:** make owner queue concurrency live and uncapped ([5870ca0](https://github.com/Bonzar/craft/commit/5870ca065826db5df733273c07e51e9cc9f38fe7))
* **base:** preserve grounded capture reuse in TEST ([ae50450](https://github.com/Bonzar/craft/commit/ae50450d0d4fe30d9f65c4b933678de437170525))
* **base:** preserve queue policy when clearing TEST ([0f35403](https://github.com/Bonzar/craft/commit/0f3540326b716ce266b268748ba6c1b22c8b3247))

## [9.2.12](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.11...assertion-memory-v9.2.12) (2026-12-09)


### Bug Fixes

* **assertion-memory:** identify post-bind answer failure stage in the internal journal ([#628](https://github.com/Bonzar/craft/issues/628)) ([42eb85f](https://github.com/Bonzar/craft/commit/42eb85fb5e0e71b0fdb972e3348cb5c2f6999fde))

## [9.2.11](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.10...assertion-memory-v9.2.11) (2026-12-09)


### Bug Fixes

* **assertion-memory:** blind answer verification to candidate question labels ([#626](https://github.com/Bonzar/craft/issues/626)) ([5581e83](https://github.com/Bonzar/craft/commit/5581e8377fde1b957fba40ff206bc5b8561ad070))

## [9.2.10](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.9...assertion-memory-v9.2.10) (2026-12-09)


### Bug Fixes

* **base:** keep asked questions and ground saved missing-detail answers ([#624](https://github.com/Bonzar/craft/issues/624)) ([ece6e32](https://github.com/Bonzar/craft/commit/ece6e32fe9e2ea75b2c4db999b535a26e3f1b8a5))

## [9.2.9](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.8...assertion-memory-v9.2.9) (2026-12-09)


### Bug Fixes

* **base:** require grounded answer coverage before publication or reuse ([#622](https://github.com/Bonzar/craft/issues/622)) ([dc43e8d](https://github.com/Bonzar/craft/commit/dc43e8d16363bc02add3f12790cd2870e0751480))

## [9.2.8](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.7...assertion-memory-v9.2.8) (2026-12-09)


### Bug Fixes

* **base:** verify requested information before reusing an existing answer ([#620](https://github.com/Bonzar/craft/issues/620)) ([770c9d4](https://github.com/Bonzar/craft/commit/770c9d492e47a75a8317f407c22df5e1fb0c02e4))

## [9.2.7](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.6...assertion-memory-v9.2.7) (2026-12-09)


### Bug Fixes

* **base:** preserve grounded answers and explicitly requested gaps ([#614](https://github.com/Bonzar/craft/issues/614)) ([8f640b1](https://github.com/Bonzar/craft/commit/8f640b17e7919d9d507706c288e7e243b7bc0d7b))
* make portable Visual card and queue navigation reliable ([#616](https://github.com/Bonzar/craft/issues/616)) ([998c296](https://github.com/Bonzar/craft/commit/998c296fc93bf16a3f8e0004be7fbc8a7bec51c3))

## [9.2.6](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.5...assertion-memory-v9.2.6) (2026-12-09)


### Bug Fixes

* **base:** abstain when evidence does not answer the question ([#611](https://github.com/Bonzar/craft/issues/611)) ([91fa833](https://github.com/Bonzar/craft/commit/91fa833dcf932acf36b5237d4fce687d9afaf506))

## [9.2.5](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.4...assertion-memory-v9.2.5) (2026-12-09)


### Bug Fixes

* remove worked examples from shared Base prompts ([#608](https://github.com/Bonzar/craft/issues/608)) ([1229ddd](https://github.com/Bonzar/craft/commit/1229dddc491e856223823ac865cf924d3a84efc5))

## [9.2.4](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.3...assertion-memory-v9.2.4) (2026-12-09)


### Bug Fixes

* **base:** answer supported requested details without topic rules ([#606](https://github.com/Bonzar/craft/issues/606)) ([66bb1dc](https://github.com/Bonzar/craft/commit/66bb1dc1b4ca9cad7c94c4ab30266d79c914edfe))

## [9.2.3](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.2...assertion-memory-v9.2.3) (2026-12-09)


### Bug Fixes

* **base:** preserve sourced dates and exact observation links ([2044efd](https://github.com/Bonzar/craft/commit/2044efd6f4450c437e1a206272aca89e3ca7adad))
* show actually answered questions and improve answer relevance ([#605](https://github.com/Bonzar/craft/issues/605)) ([a992dd4](https://github.com/Bonzar/craft/commit/a992dd4d4ef4fea7004ce038a39d45d509ce1037))

## [9.2.2](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.1...assertion-memory-v9.2.2) (2026-12-09)


### Bug Fixes

* **base:** restore scoped hosted Sites ingress in Docker ([#596](https://github.com/Bonzar/craft/issues/596)) ([152fc48](https://github.com/Bonzar/craft/commit/152fc48aa5c8410cba5778cfda55f8228c28735b))

## [9.2.1](https://github.com/Bonzar/craft/compare/assertion-memory-v9.2.0...assertion-memory-v9.2.1) (2026-12-09)


### Bug Fixes

* **base:** honor unset external App Server turn deadline ([#595](https://github.com/Bonzar/craft/issues/595)) ([8588f08](https://github.com/Bonzar/craft/commit/8588f08f6a013ce6e56f716809e285b876ca47d9))

## [9.2.0](https://github.com/Bonzar/craft/compare/assertion-memory-v9.1.32...assertion-memory-v9.2.0) (2026-12-08)


### Features

* **base:** use an isolated external Codex App Server ([8832107](https://github.com/Bonzar/craft/commit/8832107bd0c6abe4831d7c17825fcef24439c0c7))

## [9.1.32](https://github.com/Bonzar/craft/compare/assertion-memory-v9.1.31...assertion-memory-v9.1.32) (2026-12-06)


### Bug Fixes

* **release:** document digest-pinned pulls for Base and Visual ([#528](https://github.com/Bonzar/craft/issues/528)) ([d0bee75](https://github.com/Bonzar/craft/commit/d0bee7589cf90429305856c5841a8776367c7396))
* **release:** document public OCI packaging for Base and Visual ([35df1c3](https://github.com/Bonzar/craft/commit/35df1c309e8f31fbca1482d0ff105c42ef7d1e8c))
