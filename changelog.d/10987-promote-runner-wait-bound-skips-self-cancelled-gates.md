<!-- changelog: fixed -->
- **The promote cycle's runner-wait bound no longer restarts its 24 h window on a gate that was cancelled for a runner wait.** Refs #10987, Refs #11120.

  - `scripts/promote_main_cycle.sh`: since #10924 the cycle cancels its own release gate when the gate wait runs out on a runner wait. That cancelled gate became the newest gate run, so the next daily tick saw less than `AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS` (default 24) and skipped again with `runner_wait_long`.
  - The bound now walks the gate runs newest first. It skips a cancelled gate younger than the window when the gate was cancelled for a runner wait. Any one of three checks is enough:
    - The cycle run named in the gate's `[cycle:<id>]` title recorded the runner-wait cancel marker step ("Record runner-wait gate cancel for the poller retry"). This holds whether the gate's jobs were queued, waiting on a watched run, or failed only by `RUNNER_WAIT_ONLY:` steps.
    - The gate's jobs show no real failure and show runner-wait evidence.
    - A job log has the gate's own `RELEASE_GATE_RUNNER_WAIT outcome=cancel_requested` line for that run.
  - A gate that is not cancelled still counts, as before. So does a cancel with cause `other` or `unknown`, and a gate after any failed read. When the gate's jobs cannot be read, the same jobs endpoint is not read a second time. At most 3 cancelled gates are read, and the next one counts. When no gate is left, the bound is reached.
  - Every `PROMOTE_CYCLE_RUNNER_WAIT_CHECK` line except `outcome=disabled` (`bound_reached`, `clear` and `read_failed`) now ends with a new field, `skipped_self_cancels=<n>`. The `PROMOTE_CYCLE_SKIPPED reason=runner_wait_long` line ends with the same field.

What this means for consumer repos: nothing changes. This affects only this repository's promote cycle.
