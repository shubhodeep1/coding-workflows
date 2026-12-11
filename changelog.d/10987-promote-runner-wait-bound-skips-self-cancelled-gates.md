<!-- changelog: fixed -->
- **The promote cycle's runner-wait bound no longer restarts its 24 h window on a gate that was cancelled for a runner wait.** Refs #10987, Refs #11120.

  - `scripts/promote_main_cycle.sh`: since #10924 the cycle cancels its own release gate when the gate wait runs out on a runner wait. That cancelled gate became the newest gate run, so the next daily tick saw less than `AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS` (default 24) and skipped again with `runner_wait_long`.
  - The bound now walks the gate runs newest first and skips a cancelled gate younger than the window when it was cancelled for a runner wait: either its jobs show no real failure and runner-wait evidence (a job failed only by `RUNNER_WAIT_ONLY:` steps, or a job queued without a runner), or a job log has the gate's own `RELEASE_GATE_RUNNER_WAIT outcome=cancel_requested` line for that run.
  - A gate that is not cancelled, a cancel with cause `other` or `unknown`, or any failed read still counts, as before. At most 3 cancelled gates are read; the next one counts. With no gate left the bound is reached.
  - Known gap: a gate the cycle cancelled while its jobs were only queued or waiting on a watched run shows no evidence once cancelled. Without the gate's own runner-wait line it reads as `other` and still counts.
  - The `PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached` line and the `PROMOTE_CYCLE_SKIPPED reason=runner_wait_long` line end with a new field, `skipped_self_cancels=<n>`.

What this means for consumer repos: nothing changes. This affects only this repository's promote cycle.
