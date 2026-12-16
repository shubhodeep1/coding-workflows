<!-- agents: section="Workflow architecture" -->
**The promote cycle's runner-wait bound skips gates cancelled for a runner wait (Refs #10987, Refs #11120).**
- Where: `scripts/promote_main_cycle.sh`, the runner-wait bound (step 7). The bound walks the `Test & Mark Stable Release [cycle:` runs of the idle listing newest first, instead of using only the newest one. A cancelled run younger than `AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS` is skipped, and does not restart the window, in any of three cases:
  - The cycle run named in its `[cycle:<id>]` title has the step "Record runner-wait gate cancel for the poller retry" (`PROMOTE_CYCLE_GATE_CANCEL_MARKER_STEP`) ended `success`. This costs one jobs read.
  - `gate_wait_expired_real_failures` shows no real failure and shows runner-wait evidence.
  - `gate_cancel_cause` returns `runner_wait`.
- Every other run counts: one that is not cancelled, a cancel with cause `other` or `unknown`, or any failed read. An unreadable gate jobs list counts without a second read of the same endpoint. At most 3 cancelled runs are read, and the next one counts. When no run is left, the bound is reached.
- Every `PROMOTE_CYCLE_RUNNER_WAIT_CHECK` line except `outcome=disabled` (`bound_reached`, `clear` and `read_failed`) ends with `skipped_self_cancels=<n>`. The `PROMOTE_CYCLE_SKIPPED reason=runner_wait_long` line ends with the same field.
