<!-- changelog: changed -->
- **A poller-driven promotion reuses the cycle's smoke gate instead of re-running every release test job.** Refs #11258, Refs #11254 (issue #11518, plan `docs/plans/shorten-promote-cycle-plan.md` phase P3).

  - `test-and-mark-stable.yml` gains the `workflow_dispatch` input `reuse_cycle_gate` (default `false`). Its `resolve-version` job runs `scripts/release_gate_reuse_check.sh`, which outputs `gate_reused=true` only for a successful `Test & Mark Stable Release [cycle:` run of this repository on the same commit, at most `RELEASE_GATE_REUSE_MAX_AGE_HOURS` (default `72`) old, whose nine test jobs all concluded `success`. The eight test jobs are then skipped; `validate` (with its CI gate) and `release` still run, and `notify` reports the reused run.
  - `promote-main-to-stable.yml` passes `reuse_cycle_gate=true` only for a `target_sha` promotion, and only when `stable`'s copy of the release workflow declares the input. Manual promotions and `auto-release-stable.yml` patch releases keep the full gate.
  - Any mismatch, read failure or step error runs the full gate (`RELEASE_GATE_REUSE outcome=…`). Switch: `RELEASE_GATE_REUSE_SMOKE_ENABLED` (default `true`).

What this means for consumer repos: nothing; the release gate runs in this repository only.
