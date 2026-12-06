<!-- changelog: changed -->
- **`/deploy-activate` and `/verify-activation` now stop on an activation log the operator put on hold.** Refs #10643, Refs shubhodeep1/fbc_shutdown#51.

  - A log in `docs/deploy-activation/` is on hold when its `Status:` is `ON HOLD`, or its `Last note:` line contains `ON HOLD` (any letter case). A plain `Status: BLOCKED` without an `ON HOLD` note still resumes as before. A hold wins over `Status: LIVE`.
  - `/deploy-activate` then emits no step, makes no log commit or log PR, ticks nothing in the human-steps issue, and prints one line `ON HOLD — <log path>: <note> (<date>)` with how to lift the hold (edit `Status:` and remove `ON HOLD` from `Last note:` in that log).
  - `/verify-activation` reports ON HOLD as its verdict, lists no gaps or findings and opens no fix PR (`Fix PR: none — project on hold`). `— scope fix-check` is unchanged.
  - The log template's status list gains `ON HOLD`.

What this means for consumer repos: after the next `@stable` sync, a project whose activation log is marked ON HOLD is no longer resumed or re-flagged by these commands. To lift a hold, edit `Status:` and `Last note:` in its log.
