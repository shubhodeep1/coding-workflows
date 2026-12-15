<!-- changelog: changed -->
- **The review sweep's summary line now counts merge-lease-wait skips.** Refs #11160 (issue #11165). Every `AUTOFIX_SWEEP_END` line in `.github/workflows/review_autofix_sweep.yml` now ends with ` skipped_merge_lease_wait=<n>`, the number of PRs the tick skipped because they carry the merge-lease wait label (`ai:merge-lease-wait` by default). Existing tokens keep their order; no new API calls.

What this means for consumer repos: log-only; after the next `@stable` sync the sweep's `AUTOFIX_SWEEP_END` line shows how many PRs waited for the merge lease.
