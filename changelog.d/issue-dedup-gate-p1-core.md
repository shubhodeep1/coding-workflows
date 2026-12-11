<!-- changelog: added -->
- **A duplicate-issue gate is ready for the pipeline's automated issue creators.** Refs #10644 (plan `docs/plans/issue-dedup-gate-plan.md`, Phase 1; issue #10645).

  - `scripts/issue_dedup_gate.py` asks Opus 5.5 (engine role `ISSUE_DEDUP_GATE`, read-only, no token) whether each issue candidate already has an open issue, an open fix PR or a merged fix. A `high` verdict counts only after the script re-reads the cited issue, PR or commit; anything else opens the issue as today. When the Claude pool is unavailable the candidate is held, for at most 6 hours. The gate never falls back to codex.
  - The reusable workflow `.github/workflows/issue_dedup_gate.yml` runs it for a caller in another repository, and the claude-pool-broker allowlist now includes it (the broker needs a redeploy).
  - No creator calls the gate yet, so nothing changes at runtime. Switches: `ISSUE_DEDUP_GATE_ENABLED`, `ISSUE_DEDUP_GATE_HEAL_INTAKE_ENABLED`, `ISSUE_DEDUP_GATE_CHECK_TRIAGE_ENABLED` (all default `true`).
