<!-- changelog: changed -->
- **The review interim judge can run on the Claude account pool.** Refs #10483 (plan `docs/plans/claude-pool-capacity-tiers-remaining-callers-plan.md`, Phase 4).

  - When `JUDGE_INTERIM_ENABLED=true`, the "Resolve AI engine" step resolves the new model role `JUDGE_INTERIM` (Sonnet 5.5, read profile, utility tier) and the interim judge runs it in the read-only review sandbox on Claude. `JUDGE_INTERIM_ENABLED` still defaults to `false`.
  - Without a pool account in the role's tier the judge skips the Claude sandbox and applies the usual fallback policy: `all_gated` (or `AI_ENGINE_FALLBACK_POLICY=always`) runs sandboxed OpenCode as before, and `no_credential` is refused (`JUDGE_INTERIM_PASS_FAIL reason=claude_refused`), as a sandboxed Claude run would be. The judge alone never makes the review wait on Claude capacity: "Defer review on Claude capacity" now reads the new step output `any_claude_core`, which leaves the judge out.
  - When the pool has no capacity (exit 75) the judge runs sandboxed OpenCode on `MODEL_EDITOR` as before. A refused Claude run logs `JUDGE_INTERIM_PASS_FAIL reason=claude_refused`; any other failure logs `reason=claude_failed`. The judge stays advisory and fail-open.
  - The review sandbox now accepts `JUDGE_INTERIM` on Claude with read access only; write access and the ChatGPT engine stay refused.
  - New repo variable `AI_ENGINE_JUDGE_INTERIM` (default empty, role default `claude`).
  - Rollback: set `AI_ENGINE_JUDGE_INTERIM=codex`, or set the role's `engine` to `codex` in `.github/ai/claude_engine.json`.

What this means for consumer repos: nothing unless they set `JUDGE_INTERIM_ENABLED=true`; then the interim judge uses the Claude pool when one is configured.
