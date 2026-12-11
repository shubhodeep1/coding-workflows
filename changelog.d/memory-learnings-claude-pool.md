<!-- changelog: changed -->
- **Memory maintenance extracts repository learnings on the Claude account pool.** Refs #10483 (plan `docs/plans/claude-pool-capacity-tiers-remaining-callers-plan.md`, Phase 2).

  - The monthly learnings extractor runs as model role `MEMORY_LEARNINGS` (Sonnet 5.5, read profile, utility tier) through the isolated `claude_run`. When the pool has no capacity it calls OpenRouter as before; a refused or failed Claude run skips the learnings with a warning, and compaction still runs.
  - Callers without `id-token: write` or without a broker keep OpenRouter and log `AI_ENGINE_SELECTED role=MEMORY_LEARNINGS engine=codex reason=<reason>`.
  - The broker allowlist now names `memory_maintenance.yml`; the broker Worker must be redeployed before the Claude path is granted.
  - Rollback: set the repository variable `AI_ENGINE_MEMORY_LEARNINGS=codex`, or the role's `engine` to `codex` in `.github/ai/claude_engine.json`.

What this means for consumer repos: after the next `@stable` sync the `ai-memory-maintenance.yml` wrapper grants `id-token: write`. Until then the extractor keeps using OpenRouter.
