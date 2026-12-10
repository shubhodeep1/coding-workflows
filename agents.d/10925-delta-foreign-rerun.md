<!-- agents: section="Workflow architecture" -->
Delta final CI failing on a test the base passes (issue #10925): with `FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED` on (default `true`; `false`, or any other value with a warning, is off) as well as `FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED`, `scripts/review_final_ci_failed.sh` calls `scripts/ci_cancelled_rerun.py classify-delta-foreign ... --base <base ref>` (150 s timeout) in place of `classify-delta-own`. It runs the #10916 analysis in the same process, so the run's own jobs and logs are read once, and prints the `own_tests` and non-`foreign_test` answers unchanged. On `foreign_test` it reads the base's newest finished push or scheduled CI run (`INHERITED_BASE_PATTERN` bases only). Each failed job is matched to the base job of the same name, else to its matrix family. That job must have succeeded, and its log must show every failing test as passed (`PASS <name>`, JSON `"status": "pass"`, pytest `PASSED` or unittest `... ok`) and never as failed. Answers:
- `rerun tests=<n> base_run=<id>` on attempt 1;
- `handback tests=<n> base_run=<id>` on attempt 2 or later;
- `full_run reason=base_missing|base_red_for_test|test_not_in_base|log_unreadable|tests_incomplete|time_budget|read_failed|invalid_input` otherwise.

At most 4 base job logs are read, and none starts after 80 s.

GitHub refuses to re-run a run that is still in progress, and `final-ci-failed` is part of the delta run. On `rerun` (attempt 1 only), the job therefore writes the fixed notice `DELTA_FOREIGN_RERUN_NOTICE` (`::notice::`, kept in sync between the two scripts), posts no marker and dispatches nothing. It logs `REVIEW_FINAL_CI_DELTA_FOREIGN ... outcome=rerun` and the terminal `REVIEW_FINAL_CI_FAILED ... outcome=delta_foreign_rerun_deferred`.

`_pr_ensure_final_ci` (`scripts/pr_checks_lib.sh`) sends the re-run. On `dispatch delta_failed`, it takes the newest failed `[delta]` run from its own listing (no extra call). When that run's `run_attempt` is 1, it calls `ci_cancelled_rerun.py delta-foreign-rerun --repo --run-id --pr` (90 s timeout). That makes one attempt-1 jobs GET and one annotations GET on the successful `final-ci-failed` check run, which must carry the exact notice, then one `rerun-failed-jobs` POST. When the POST is refused, one run GET follows: a run that is running again or at attempt 2 or later answers `in_flight`. `posted` or `in_flight` set `PR_FINAL_CI_OUTCOME=exists` and `PR_FINAL_CI_REASON=in_flight`, with no dispatch. Any `skip` dispatches the full run as before. A re-running delta run has `status != completed`, so `PR_FINAL_CI_JQ_DECISION_DEF` answers `exists in_flight` while it runs.

On attempt 2, `handback` takes the normal hand-back: the `ai:final-ci-failed:v1` marker (first sentence: the re-run failed again on tests the base passes) and the review dispatch. A marker that cannot be recorded dispatches the full run, as for #10916.

Loop guard: only attempt 1 is ever re-run. The classifier answers `rerun` on attempt 1 only, the shell checks `FINAL_CI_FAILED_RUN_ATTEMPT == 1`, and `_pr_ensure_final_ci` re-runs only `run_attempt == 1`. A later `dispatch delta_failed` at attempt 2 gets the full run (the #10916 fail-open).

Tests: `tests/test_review_final_ci.py`.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `REVIEW_FINAL_CI_DELTA_FOREIGN` — `scripts/review_final_ci_failed.sh` (issue #10925): `REVIEW_FINAL_CI_DELTA_FOREIGN pr=<n> head=<sha> outcome=rerun|handback base_run=<id> tests=<n>` or `outcome=full_run reason=<token>`, for a failed delta final-CI run that failed on a test the PR does not add or change. `REVIEW_FINAL_CI_FAILED` also logs `outcome=delta_foreign_rerun_deferred base_run=<id> tests=<n>` (terminal) and `outcome=delta_foreign_handback tests=<n>`.
LOG_PREFIX.name=REVIEW_FINAL_CI_DELTA_FOREIGN
- `REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN` — `scripts/pr_checks_lib.sh` `_pr_ensure_final_ci` (issue #10925): `REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN pr=<n> head=<sha> run=<id|none> outcome=posted|in_flight|skip [reason=<token>]`, one line per `dispatch delta_failed` decision. Skip reasons: `disabled`, `attempt_unknown`, `not_attempt_one`, `helper_missing`, `helper_failed`, `no_notice`, `no_final_ci_job`, `jobs_unreadable`, `annotations_unreadable`, `refused`, `invalid_input`, `read_failed`.
LOG_PREFIX.name=REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN
