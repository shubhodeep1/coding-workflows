<!-- changelog: fixed -->
- **Consumer pollers read the review-support pin from the default branch.** Refs shubhodeep1/tele-funtoken-msg-scoring#6923, Refs #9487, Refs #6625 (issue #11715).

  - `_noop_cap_review_support_sha` (`scripts/orchestrate_poll_process.sh`) used to read the `review_autofix.yml@<sha>` pin from `.github/workflows/ai-review.yml` in the working tree. The judge checkout earlier in the tick can leave an `orchestrator/project-*` branch checked out that still pins an older release. In tele-funtoken-msg-scoring#6923 the poller treated that older release as new, so `ISSUELESS_REVIEW_RETRY` spent the PR's one automatic retry on the release that had just failed.
  - The poller now reads the file from the default branch ref (`git ls-tree` plus `git cat-file`). It takes the default branch name only from values it already holds and makes no GitHub API call. A symlinked file is still refused.
  - When the default branch name is not known yet in a tick, or its ref or file cannot be read, the support SHA stays unresolved. The poller never falls back to the working tree. The issueless retry then waits for a later tick, and the no-op fingerprint-cap skip keeps the pre-#6625 rule. In this repository the poller still uses its engine SHA, as before.

What this means for consumer repos: nothing to do, and there is no switch to set.
