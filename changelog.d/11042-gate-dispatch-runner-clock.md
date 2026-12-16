<!-- changelog: fixed -->
- **A release-gate child that waits long for a runner no longer ends the gate when it then finishes on time.** Refs #11042, Refs #10924, Refs #10541, Refs #11018.

  - `scripts/dispatch_and_watch_workflow_run.sh` takes `--max-runner-wait-secs <cap>` (default 0, off). With it, the completion watch counts from the moment the child run leaves `queued` instead of from dispatch; the queue wait before that is bounded by the cap. One `DISPATCH_WATCH_RUNNER_CLOCK outcome=started|cap_reached` line reports it. No new GitHub API calls.
  - `test-and-mark-stable.yml` passes the cap on the standalone validate (3600 s), orchestrate-decompose (3600 s), validation-refresh, update_workflows and memory-maintenance (1800 s each) dispatches, and raises their step and job `timeout-minutes` by it. The completion watch values are unchanged.
  - A child that never gets a runner still ends the gate as a runner wait (same `DISPATCH_WATCH_RESULT` and `RELEASE_GATE_RUNNER_WAIT` lines, same same-day retry). The step still cancels the child, then leaves the job failure to a new `RUNNER_WAIT_ONLY:` step, so the runner wait is not counted as a real failure.
  - Repo variable `DISPATCH_WATCH_RUNNER_CLOCK_ENABLED=false` restores the watch from dispatch.

What this means for consumer repos: nothing changes; only the release gate passes the new flag.
