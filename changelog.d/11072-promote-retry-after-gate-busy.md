<!-- changelog: fixed -->
- **The poller now retries a `[cycle-retry]` promote cycle that skipped `gate_busy`.** Refs #11072, Refs #10266, Refs #10037

  - `promote-main-to-stable.yml` gains the `cycle` job step "Record gate-busy retry skip for the poller retry". It runs only when a `[cycle-retry]` run (`workflow_dispatch` with `cycle_retry=true`) skipped `gate_busy`, and logs `PROMOTE_CYCLE_RETRY_MARKER cause=gate_busy_retry run=<id>`.
  - `promote_cycle_retry_check` in `scripts/promote_main_cycle.sh` reads that marker from the jobs response it already fetches (no new API call) and re-dispatches the cycle at least 60 minutes later, logged with `reason=gate_busy_retry`. It shares the `PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX` cap (24 h and per-tip counts), the 24 h stale cut-off and the `wait_long` runner-queue deferral with the gate-cancel retry.
  - Scheduled and plain manual `gate_busy` skips are unchanged; the release-blocker `cycle_gate_unavailable` streak reporter keeps owning them.

What this means for consumer repos: nothing changes; no new inputs, variables or switches.
