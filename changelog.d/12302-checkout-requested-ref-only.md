<!-- changelog: changed -->
- **The final-CI delta job and the security audit no longer download every branch of the repository.** Refs #12302. `fetch-depth: 0` made `actions/checkout` fetch all heads and tags (about 5,460 branches here, among them the large `ai-memory` branch): 726-931 s per `tests-main-delta` checkout and up to 487 s per audit-data checkout, and run 52168288080 hung for the job's whole hour. A depth above 0 fetches only the requested ref:
  - `.github/workflows/ci.yml`, job `tests-main-delta`, "Checkout repository": depth 2 for the PR-delta final CI dispatch (the merge commit and its two parents, all `select` reads), 1000000 (the pushed ref's whole history) on a push. A 5-minute step limit. "Verify the final-CI merge ref is current" now passes `--depth 2`.
  - `.github/workflows/security-audit.yml`, "Checkout audit data": depth 1000000 (the audited commit's whole history) and a 15-minute step limit. For a branch audit, "Verify audit data and resolve scope" then fetches the default branch alone into `refs/remotes/origin/<default>` (no tags, up to 3 tries of at most 300 s, the job token passed to that one command only and never stored or printed). When the fetch fails, the step stops with its existing merge-base error.
  - A previously audited commit missing from the smaller clone gives a full audit, as a non-ancestor does; the audit is never narrowed.
  Rollback: revert this change.

What this means for consumer repos: nothing to do.
