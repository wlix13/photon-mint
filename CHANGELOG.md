# Changelog

## [1.1.0](https://github.com/wlix13/photon-mint/compare/v1.0.0...v1.1.0) (2026-12-29)


### Features

* **db:** add receipts and push migration, statements, and repos ([ed07c6a](https://github.com/wlix13/photon-mint/commit/ed07c6a6675d67b82ccd1a85b0403438e246199a1d2a801a9ab91df43274d0ce))
* **push:** add VAPID Web Push notifier and cron reminders ([6f0732b](https://github.com/wlix13/photon-mint/commit/6f0732b8e7ffbd1419c17316cadbd7761ceddcaecb208e78d64f4eb7d9c0ef99))
* **receipts:** add receipt parser, AI extractor, and email handler ([1de0e39](https://github.com/wlix13/photon-mint/commit/1de0e39c8a1dbf1e690dac83f589460471020018983a3045a950edbdb18ba656))
* **web:** add receipt inbox, push endpoints, and settings UI ([1e03a13](https://github.com/wlix13/photon-mint/commit/1e03a1350cbb5760fa8c68dfcaf50a0ef33826bc912296d4640aeb5c17f1248d))


### Bug Fixes

* **ci:** quote regex file patterns in labeler config ([3382e63](https://github.com/wlix13/photon-mint/commit/3382e63087e5bbba39152753017f815f8487f711666adcf94cc5ac8e65ebc6db))
* **cron:** isolate workspace errors and return 404 on double-confirm ([fa873cd](https://github.com/wlix13/photon-mint/commit/fa873cd2017f2359bca09601863951929534a0eb5649509b425f10e09aa5d037))


### Documentation

* **skills:** add backward-compatible D1 migration rules ([460012a](https://github.com/wlix13/photon-mint/commit/460012a831a581bb343ac830f978015d7ed356e46adc5120f0d5aeb9f2f48290))

## 1.0.0 (2026-12-28)


### Features

* **ci:** github workflows, security checks and release automation ([fbf37ac](https://github.com/wlix13/photon-mint/commit/fbf37ac49b7272c58d48fec57b5be9604f3ee4778115a6518b7d1d1fff969af0))
* **domain:** multi-currency money math, ledger validation and recurring schedule ([5678a7c](https://github.com/wlix13/photon-mint/commit/5678a7c81f944a3a871228ce9be7e1acd06b5415a3513a4e787c9b0c0fa4cf42))
* **fx:** exchange rate providers, lookup table and scheduled cron engine ([37818e2](https://github.com/wlix13/photon-mint/commit/37818e220b0d093606c5c4d2ebafeb6605881553eb2857767dc1691bce636a7a))
* **infra:** sqlite and d1 repositories over shared sql statements ([2c203f8](https://github.com/wlix13/photon-mint/commit/2c203f856d028612567661367428e579e4172b4b7c752015d5a5a507253600b1))
* **scaffold:** project tooling, schema migration and worker config ([3e2c759](https://github.com/wlix13/photon-mint/commit/3e2c75920bafa3ef12e1d35c00439d13416d479e3727657ca7554209237ba744))
* **ui:** quiet obsidian matte theme, brand icons and client interactions ([86649aa](https://github.com/wlix13/photon-mint/commit/86649aa3d3396b1445ba670b1dcf4fe48eb819d616bbd87c69b5756a9cc813bd))
* **web:** fastapi worker entrypoint, auth, htmx routes and templates ([1f8a623](https://github.com/wlix13/photon-mint/commit/1f8a623a3efc45ac3ce299f3349a81d08c9f3d507d5f607c9eea21ce67f2aa9b))
