<!-- agents: section="Workflow architecture" -->
Delta final CI failing only on the PR's own tests (issue #10916): a failed delta final-CI run (`CI [pr:<n>] [delta]`, `ci.yml` input `pr_delta`) normally gets the full suite from `scripts/review_final_ci_failed.sh` (the `final-ci-failed` job; `FINAL_CI_FAILED_SYNC_QUICK` stays true for it). When `FINAL_CI_FAILED_PR_DELTA` is `true` (`pr_delta` set and `sync_quick` not set) the script first runs `scripts/ci_cancelled_rerun.py classify-delta-own --repo <o/r> --run-id <id> --attempt <n> --pr <n> --changed-files <n>` (120 s timeout). It answers `own_tests tests=<n>` only when all of these hold, and `not_own reason=<token>` otherwise:
1. The run's attempt has 1 to 4 failed jobs (the aggregates `lint`, `final-ci-failed` and `budget-watch` are ignored) and no cancelled or timed-out job.
2. Each failed job's log names at least one failing test and fewer than `FAILING_TEST_LIMIT` (parsed by `extract_failing_tests` in `scripts/workflow_failure_heal.py`); no log read starts after 55 s.
3. The PR's `pulls/<n>/files` listing reads completely (exactly ceil(`changed_files`/100) pages, at most 3, entry count equal to `changed_files`), and every added or modified `tests/**.py` file has a `patch`.
4. Every failing test is the PR's own: its bare name (after the last `::`, any `[param]` removed) is defined as `def <name>(` (or `async def`) on a `+` line of one of those patches, or its `file::name` id names a test file the PR adds.

`not_own` reasons: `invalid_input`, `jobs_unreadable`, `non_test_failure`, `failed_job_count`, `parser_unavailable`, `time_budget`, `log_unreadable`, `no_tests`, `tests_incomplete`, `too_many_files`, `files_unreadable`, `patch_unavailable`, `foreign_test` (with a sanitised `name=`), `read_failed`. The shell adds `disabled`, `fork_head`, `invalid_input`, `pull_unreadable` and `classifier_failed`.

On `own_tests` the script logs `REVIEW_FINAL_CI_FAILED ... outcome=delta_own_tests_handback tests=<n>`, dispatches no full run and falls through to the normal hand-back (trusted-marker check, infra verdict, `ai:final-ci-failed:v1` marker, review dispatch, terminal `redispatched` / `already_reported` line); the inherited-from-base check is skipped on that path to keep the job inside its 5-minute limit. The head's red `lint` then revokes a merge-lease holder through `final_ci_failed`. Any other answer logs `REVIEW_FINAL_CI_DELTA_OWN pr=<n> head=<sha> outcome=full_run reason=<token>` and dispatches the full run as before. Plain sync-quick runs never run the classifier. `changed_files` comes from the script's existing `GET pulls/<n>` read. Switch: `FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED` (default `true`; `false`, or any other value with a warning, keeps the full run).

API cost, only on a failed delta run: 1 jobs read, at most 4 job-log reads and 1 `pulls/<n>/files` page per 100 changed files (at most 3).

Tests: `tests/test_review_final_ci.py`, `tests/test_merge_lease.py`.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `REVIEW_FINAL_CI_DELTA_OWN` — `scripts/review_final_ci_failed.sh` (issue #10916): `REVIEW_FINAL_CI_DELTA_OWN pr=<n> head=<sha> outcome=full_run reason=<token>`, logged when a failed delta final-CI run is not handed back as failing only on the PR's own tests and gets the full run. `REVIEW_FINAL_CI_FAILED` also logs `outcome=delta_own_tests_handback tests=<n>` (before its terminal `redispatched` / `already_reported` / `marker_failed` / `dispatch_failed` line) when it is.
LOG_PREFIX.name=REVIEW_FINAL_CI_DELTA_OWN
