<!-- changelog: changed -->
- **A new promote cycle starts as soon as its blocker clears, and a released pin ends its cycle early.** Refs #11258, Refs #11254, Refs #11209, Refs #11160 (issue #11282, plan `docs/plans/shorten-promote-cycle-plan.md` phase P2).

  - The `cycle` job of `promote-main-to-stable.yml` records three new marker steps: a `cycle_in_flight` skip, a dispatched cycle, and a smoke-gate failure. The orchestrator poller's same-day retry re-dispatches the cycle (`cycle_retry=true`) once no `ai:comprehensive-test-pending` issue is open (`PROMOTE_CYCLE_RETRY ... reason=cycle_ended`), or once `main` has a code change after a failed smoke gate (`reason=gate_failed_main_moved`). Both share the existing `PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX` cap and runner-wait check; a failed read dispatches nothing.
  - The poller ends a pinned cycle whose `promote-cycle-frozen` tag is gone or holds another commit: one "Promotion abandoned" comment, state `deferred`/`pin_released`/`ended_early`, and the label is removed, so the project finishes as a normal project and the next cycle can start (`COMPREHENSIVE_PROMOTION_PIN_RELEASED ... outcome=ended_early`).
  - Switch: `PROMOTE_CYCLE_EVENT_START_ENABLED` (default `true`). Any other value restores the previous behaviour on the next run.

What this means for consumer repos: nothing, unless the repository runs the daily promote cycle; then a new cycle no longer waits for the next 00:00 tick.
