<!-- changelog: fixed -->
- **The release gate's dispatch watcher no longer fails a child run that completed just after its deadline, and reads with the job token.** Refs #10541 (fix-up issue #10544).

  - After the completion deadline, `scripts/dispatch_and_watch_workflow_run.sh` makes one more status read of the watched run. When it has completed, the step writes `run_id` and `workflow_conclusion` and passes or fails exactly as the polling loop does; otherwise the timeout diagnosis, `DISPATCH_WATCH_RESULT` and the final `::error::... timed out` line are unchanged.
  - The watched run's jobs read for the runner-wait check now tries the job token first and falls back to the PAT, like the registration and status polls.
  - When a runner wait stops the release gate, failed gate jobs named in `DISPATCH_WATCH_STOP_IGNORE_JOBS` (default `workflow-log-analysis-test`, a `continue-on-error` job; space-separated exact names; set it empty to count every failure) no longer block the cancel. A plain `Gate jobs left out of the failure count ...` line reports how many were left out.
  - Switch: `DISPATCH_WATCH_FINAL_READ_ENABLED` (default `true`). Set it to `false` to restore the previous behaviour for all three changes; any other value also turns them off and logs a warning. No timeout or log prefix changes.

What this means for consumer repos: nothing to do; the watcher runs only in the release gate.
