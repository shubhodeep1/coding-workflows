<!-- changelog: fixed -->
- **The pre-dispatch delta count now works in the deterministic-skip merge and uses the repository's cap everywhere.** Refs #10317 (issue #10401).

  - The review and poller merge-lease steps now pass `MERGE_BASE_SYNC_DELTA_MAX_TEST_FILES` (default 60), so the count compares against the same cap as the `tests-sync-quick` verify step.
  - The `deterministic-skip-merge` job's helper checkout now includes the test selector, and the count runs from the PR-head checkout of its security pass when the job's directory is not a git work tree. When the security pass is off, the job now makes its own PR-head checkout for the count, with the job token and no stored credentials. An over-cap selection there now starts the full suite at once instead of a quick run that fails. If that checkout fails, the quick run is kept as before.
