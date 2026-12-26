<!-- agents: section="Workflow file size limit" -->
- `deterministic-skip-merge` merge step script (#11460): the budget watch
  reported `review_autofix.yml` at 400,278 bytes, so the body of the
  "Mark PR review-skipped, mark linked issues ready-to-merge, enable
  auto-merge" step moved verbatim to
  `scripts/review_autofix_step_deterministic_skip_merge.sh` (the file is now
  about 378,400 bytes). The step keeps its `name:`, `if:` and `env:` and uses
  the #8333 `.codex-freshness-src` wrapper: the script is in that job's
  sparse checkout, in `REQUIRED_BOOTSTRAP_SCRIPTS` and in
  `REVIEW_AUTOFIX_SKIP_MERGE_JOB_STEP_SCRIPTS`. A failed or unverified
  freshness checkout now fails the step with `::error::` instead of running
  the degraded inline body (which already refused auto-merge). Tests that
  read the body (`test_pr_merge_state_guard.py`,
  `test_pr_base_freshness_gate.py`, `test_review_freshness_ci_failed.py`,
  `test_merge_lease_inline_sync.py`) use `expanded_review_autofix_text()`.
  No new log prefix.
