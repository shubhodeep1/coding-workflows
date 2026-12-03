<!-- agents: section="Workflow architecture" -->
**A final CI run cut off only by a time limit, on a job with an open budget issue, is re-run once by the sweep (issue #10440, Refs #10413).**
- On the lint-aggregate-only path of `classify_runner_shutdown` (`scripts/ci_cancelled_rerun.py`), the same time-limit cut-offs as the stale-workflow class (#10093) return `budget_timeout` when all of the following hold:
  - `budget_timeout_enabled` is set and head and base are given (reusing `stale_workflow_head` / `stale_workflow_base`);
  - the stale verdict does not apply. When stale checking is on, the contents pair is read first and a stale answer still wins;
  - `workflow_pair_verdict` reports that the head and base limits agree: equal blobs, or both `timeout-minutes` parse and are equal for every cut-off job;
  - `open_budget_issue_numbers` finds, in one GET of the open `ai:ci-budget` issues, an issue by a Bot or OWNER/MEMBER/COLLABORATOR carrying `<!-- ai:ci-budget:v1 kind=job_duration subject=<job base name> -->` for every cut-off job.
- Failure handling: a failed issues read, a missing marker, an unreadable contents pair in the sweep, or limits that disagree return `genuine`, which is today's result. The verdict is in `INFRA_VERDICTS`, so it gets the sweep's once-per-head `rerun-failed-jobs` POST.
- Sweep (`process`):
  - It reads the snapshot's optional `base_ref` and passes `stale_workflow_check=False`, so it never runs the stale class itself.
  - It memoises the issues read per tick (`budget_issue_cache`).
  - It reads the contents pair only after every job matched an issue.
  - The in-run deferral posts no marker. When the sweep's own check of a final-CI run answers `genuine` (the issue was closed, the base limits changed or a read failed since), `classify_runner_shutdown(..., budget_deferral_pr=<pr>)` reads the `final-ci-failed` job's annotations once (`budget_deferral_noticed`) and returns `budget_timeout` when its `::notice::` matches `BUDGET_DEFERRAL_NOTICE` for that PR, so a deferred head is always re-run once (log `issues=none`). `process` passes `budget_deferral_pr` for every final-CI candidate, also when the budget class is off for it (switch `false` or no usable `base_ref`); the notice check then runs without the issues or contents reads. Keep the notice text in `scripts/review_final_ci_failed.sh` in sync.
- `classify_runner_shutdown` defaults `budget_timeout_enabled` to `False`, so other callers (`scripts/check_failure_triage.sh`) are unchanged.
- `scripts/review_final_ci_failed.sh` passes the head and base whenever its budget deferral is possible: infra deferral on, a valid base ref, and `CI_BUDGET_TIMEOUT_RERUN_ENABLED` on. Otherwise it runs the classifier with that switch `false`. It handles the verdict like an infra verdict: `outcome=infra_rerun_deferred reason=budget_timeout`, no marker, no review dispatch.
- Known gap (issue #10440 item 3, not yet met): the merge lease is not held while the deferred re-run is pending. Until the sweep's re-run starts, `_merge_lease_pr_eligible` (`scripts/pr_checks_lib.sh`) still reports the failed attempt 1 as `final_ci_failed`, and `scripts/review_merge_train.sh` revokes the holder (`revoked_final_ci_failed`; its `holder_runs_active` hold covers only `revoked_no_head_gate`). The existing infra verdicts have the same gap. A lease hold for a pending deferral needs those two files, which are outside this change's plan grant, so it is left to a follow-up.
- Switch: `CI_BUDGET_TIMEOUT_RERUN_ENABLED` (default `true`), forwarded by `ci.yml` (`final-ci-failed`) and `review_autofix_sweep.yml` ("Re-run cancelled CI failed jobs once").
- Tests: `tests/test_ci_cancelled_rerun.py`, `tests/test_review_final_ci.py`.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `CI_BUDGET_TIMEOUT_RERUN` — `scripts/ci_cancelled_rerun.py` (issue #10440). Format: `CI_BUDGET_TIMEOUT_RERUN verdict=budget_timeout run=<id> jobs=<base,names> issues=<n,...> source=classify_run|sweep[ action=rerun|rerun_refused]`.
  - `classify-run` prints the line before its verdict word, and `scripts/review_final_ci_failed.sh` forwards it to stderr only when it matches that fixed shape.
  - The sweep prints it after its `CI_CANCELLED_RERUN` decision.
  - Only validated job base names and issue numbers are printed.
- Related new values on existing prefixes: `CI_CANCELLED_RERUN` also logs `action=rerun reason=budget_timeout`, and `REVIEW_FINAL_CI_FAILED` also logs `outcome=infra_rerun_deferred reason=budget_timeout`.
LOG_PREFIX.name=CI_BUDGET_TIMEOUT_RERUN
