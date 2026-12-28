<!-- changelog: changed -->
- **Heal intake waits for a second occurrence before filing a single inconclusive phase failure.** Issue #11918.

  - A `phase_failure` report that the diagnosis model itself classified `inconclusive` on its first failure no longer opens a heal issue; its fingerprint is recorded in a rolling `actions/cache` map, and a second report with the same fingerprint within `WORKFLOW_HEAL_INCONCLUSIVE_SINGLE_WINDOW_DAYS` (default 7) files as before.
  - Other report kinds, streaks of 2 or more, lineage generation 2 or more, heal-scope recovery, the intake's fallback diagnosis and every intake remap to `inconclusive` are never gated, and a failed lookup, an unreadable marker or a failed local marker write files the report. A failed cache save after a skip is not retried; an exact-key lookup confirms the save, and a failed or unconfirmed save logs `WORKFLOW_HEAL inconclusive_single outcome=save_failed` with a warning and a WARNING alert.
  - New log line `WORKFLOW_HEAL skip reason=inconclusive_single ...`; off switch `WORKFLOW_HEAL_INCONCLUSIVE_SINGLE_GATE_ENABLED` (default `true`).

What this means for consumer repos: nothing to do; set the repository variable `WORKFLOW_HEAL_INCONCLUSIVE_SINGLE_GATE_ENABLED=false` in coding-workflows to file every inconclusive report again.
