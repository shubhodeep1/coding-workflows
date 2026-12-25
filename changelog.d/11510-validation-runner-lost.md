<!-- changelog: fixed -->
- **A validation run that lost its runner no longer parks the project as a harness error.** Refs #11510

  - The poller now tells a lost runner apart from a harness failure, using the job data it already reads. A run counts as lost when its `validate` job was cancelled or failed before the `Run validation` step completed, and it either ran to the 180-minute timeout or reported no completed step. A preflight failure is never counted as lost.
  - A lost run is logged as `VALIDATION_RUN_LOST`, does not count toward `MAX_VALIDATION_DISPATCHES_PER_CYCLE`, and is re-dispatched after the usual one-hour back-off.
  - When a cycle loses as many runs as that cap allows, the project is held with reason `runner_lost`. It stays `ai:validating`, gets no `ai:validation-failed` / `ai:harness-broken` label and spends no recovery attempt. The poller sends one probe run per back-off and resumes on its own once a run reaches a verdict. When a cycle loses twice that many runs, the poller sends one CRITICAL alert and tracking comment (`VALIDATION_RUNNER_LOST_HOLD outcome=ceiling_alert`), because a harness that hangs until the job timeout looks the same as a lost runner. The hold and its probe runs continue.
  - A run that completed its steps but ended without a verdict still counts and ends as `harness_error`, as before.
  - New setting `VALIDATION_RUNNER_LOST_MIN_JOB_MINUTES` (default `180`). New log lines: `VALIDATION_RUN_LOST`, `VALIDATION_RUNNER_LOST_HOLD`, and the `VALIDATION_DISPATCH_CAP` outcomes `runner_lost_backoff` and `runner_lost_probe`.

What this means for consumer repos: nothing to change. Projects already parked by lost runners before this change resume with `/revalidate`.
