<!-- agents: section="Workflow architecture" -->
- **Clarify negative-test runner wait (issue #10910).** In `test-and-mark-stable.yml`, job `clarify-rejects-unsolvable-test`, the step "Wait for clarify to flag for clarification" sources `scripts/test_and_mark_stable_clarify_negative_wait.sh` from the job's checkout. A missing file is fail open: the fixed 1,500 s deadline. The step "Capture clarify run id (negative test)" does not source it (#11059): it reads `actions/runs?event=issues&created=>...` and matches the workflow path suffix `clarify.yml`, the exact `display_title` and a conclusion other than `skipped`.
  - The #11059 rate-limit credit of the wait step is reset to 0 each time `clarify_negative_wait_extend` moves the deadline, so credit earned against the old deadline is not carried onto the runner-wait step or onto `started_at` + 1,500 s; a slow poll after the move can earn up to 600 s of new credit against the new deadline. A slow poll that lands past the #11059 hard ceiling with no confirmation pending still calls `clarify_negative_wait_extend` before the step gives up.
  - `clarify_negative_find_run_id` (used by `clarify_negative_wait_extend` when the capture step found no run id) matches the issue's run with `actions/runs?event=issues`, a `created=` window from issue creation −5 s to +600 s, the workflow name `^(Internal: )?AI Clarify$`, an exact `display_title` and a conclusion other than `skipped`. The reusable `clarify.yml` has no runs of its own.
  - `clarify_negative_wait_extend` runs only once the deadline has passed without a verdict:
    - queued clarify job: deadline +60 s, until `CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS` (default 2700, clamped to 1500..2700) measured from the run's `created_at`;
    - started job: `started_at` + 1,500 s, cut by the wait step to issue time + cap + 60 s + 1,500 s (the window `timeout-minutes` holds). A cut means the job got its runner past the cap: the step logs `outcome=started_budget_capped`, and a wait that then ends without a verdict is reported as a runner wait (`outcome=runner_wait_cap`, `runner_wait=true`), as when a read sees the job still queued past the cap;
    - read failure, no run, or the budget spent: the old timeout.
  - At the cap the wait step writes `runner_wait=true` and `runner_wait_secs=<n>` and exits 0. The step `RUNNER_WAIT_ONLY: clarify run got no runner` then fails the job with `Clarify run never got a runner within <n>s (runner wait, not a clarify failure)`.
  - **Runner-wait step marker.** `dispatch_watch_stop_release_gate` in `scripts/dispatch_and_watch_workflow_run.sh` leaves a gate job out of the `real_failure_present` count when its failed steps all have names starting with `DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX` (`RUNNER_WAIT_ONLY:`). There must be at least one such step, and the job must not be `timed_out`. A plain line reports `runner_wait_only_jobs=<n>`.
  - Another gate job marks a runner-wait failure the same way: let the waiting step exit 0 with an output, and fail in a separate step whose name starts with that prefix. Any other failed step still counts as a real failure.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `CLARIFY_NEGATIVE_WAIT` (`scripts/test_and_mark_stable_clarify_negative_wait.sh` and the wait step of `clarify-rejects-unsolvable-test` in `test-and-mark-stable.yml`, #10910): one of
  - `outcome=extended reason=runner_wait queued_secs=<n>`
  - `outcome=started_budget started_at=<iso> remaining_secs=<n>`
  - `outcome=started_budget_capped queued_secs=<n> remaining_secs=<n>`
  - `outcome=budget_spent started_at=<iso>`
  - `outcome=fail_open reason=run_lookup_failed|run_not_found|jobs_read_failed|not_waiting`
  - `outcome=runner_wait_cap queued_secs=<n> cap_secs=<n>`
LOG_PREFIX.name=CLARIFY_NEGATIVE_WAIT
