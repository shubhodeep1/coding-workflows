<!-- changelog: changed -->
- **The release-gate soft-error analyser runs on the Claude account pool.** Refs #10483 (plan `docs/plans/claude-pool-capacity-tiers-remaining-callers-plan.md`, Phase 3).

  - The 17 soft-error analyser calls in 7 `test-and-mark-stable.yml` jobs run as model role `SOFT_ERROR_ANALYZER` (Sonnet 5.5, read profile, utility tier) through the isolated `claude_run` when the job's Claude pool step reports `available=true`. Report headers then name `claude-sonnet-5-5 (claude pool)`.
  - When the pool has no capacity the analyser calls OpenRouter as before. A refused Claude run writes the new status `claude_refused`; any other failure writes `call_failed`. The analyser stays non-blocking.
  - The Claude prompt is capped by `SOFT_ERROR_CLAUDE_CHAR_BUDGET` (default 3000000 characters); the OpenRouter path stays untruncated.
  - The broker allowlist now names `test-and-mark-stable.yml`; the broker Worker must be redeployed before the Claude path is granted.
  - Rollback: the `run-soft-error-analyzer` action's `engine` input defaults to `codex`; or set the role's `engine` to `codex` in `.github/ai/claude_engine.json`.

What this means for consumer repos: nothing. Only this repository's release gate changes.
