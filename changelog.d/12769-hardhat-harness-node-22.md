<!-- changelog: fixed -->
- The `node-hardhat-solidity` validation image now builds on `node:22-bookworm` instead of Node 20, so `npm ci` installs Hardhat's EDR native binding (`engines.node >= 22`) and the suite no longer fails with "Cannot find native binding". `node-runtime` stays on Node 20. Refs #12769, #12754.
