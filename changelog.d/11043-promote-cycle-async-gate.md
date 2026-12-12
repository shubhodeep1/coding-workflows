<!-- changelog: changed -->
- **The daily promote cycle no longer holds a runner while its smoke gate waits for runners.** Refs #10924, Refs #11018 (issue #11043).

  - With `PROMOTE_CYCLE_ASYNC_GATE_ENABLED` (default `true`), the `cycle` job of `promote-main-to-stable.yml` runs every guard, dispatches the smoke gate, uploads its state as the `promote-cycle-state` artifact, logs `PROMOTE_CYCLE_GATE_STARTED` and ends (`outcome=gate_started`). A gate that takes longer than the 360-minute job limit can now still lead to a proving run.
  - The orchestrator poller's new step "Finish a promote cycle whose smoke gate completed" dispatches one `Promote main to stable [cycle-finish] [gate:<id>]` run (new `workflow_dispatch` input `cycle_finish_gate_run`) when the gate completes, or once it has run `PROMOTE_CYCLE_GATE_MAX_HOURS` (default 24; that finish ends the cycle with `smoke_gate_timeout` and releases the freeze tag). The finish run prints the same log lines and outputs as the in-job path (`PROMOTE_CYCLE_DISPATCHED`, `smoke_gate_cancelled` with the #10266 retry marker, `smoke_gate_failed`), and is idempotent per gate run.
  - While a started gate is running or waits for its finish run, scheduled ticks and retries skip with `PROMOTE_CYCLE_SKIPPED reason=gate_in_flight`. New log prefix `PROMOTE_CYCLE_FINISH`.
  - `PROMOTE_CYCLE_ASYNC_GATE_ENABLED=false` keeps the in-job gate wait exactly as before.

What this means for consumer repos: nothing; the promote cycle and the poller step run in this repository only.
