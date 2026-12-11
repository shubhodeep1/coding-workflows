<!-- changelog: changed -->
- **The review panel's Claude seat moves from Sonnet 5.5 to Opus 5.5, still on the Claude account pool.** `REVIEWER_MODELS` in `.github/workflows/review_autofix.yml` is now `anthropic/claude-opus-5.5`, `z-ai/glm-5.3-flash` and `openai/gpt-6.2-astra`.

The `anthropic/claude-opus-5.5` slot runs `claude-opus-5-5` through the Claude Code CLI in the same read-only `prepare-ephemeral claude` review sandbox as before (engine role `PANEL_REVIEWER`), never on OpenRouter. When the Opus run does not succeed (crash, timeout, refusal, malformed output, or a usage limit on every account), it retries once on `REVIEWER_POOL_FALLBACK_MODEL`, whose default moves from `claude-haiku-5-5` to `claude-sonnet-5-5`. `PANEL_REVIEWER` stays in the `utility` capacity tier, so the slot only uses pool accounts below the 0.75 utility gate and never takes capacity from the core implement and plan roles. A pool-wide outage still skips the slot with status `skipped_pool`.

| The numbers that matter | Value |
| --- | --- |
| Panel slot slug | `anthropic/claude-sonnet-5.5` to `anthropic/claude-opus-5.5` |
| Slot model / retry model | `claude-sonnet-5-5` / `claude-haiku-5-5` to `claude-opus-5-5` / `claude-sonnet-5-5` |
| `PANEL_REVIEWER` capacity tier | `utility` (gate 0.75), unchanged |

What this means for operators and consumer repos: after the next `@stable` sync the Claude seat reviews on Opus 5.5 and draws more of each pool account's usage per review, so it reaches the utility gate sooner and is skipped (`skipped_pool`) more often when the pool is busy. Reviewer health and failure metrics are keyed by slug, so the seat starts a fresh history under `anthropic/claude-opus-5.5`. A repo variable `REVIEW_TIER_LITE_REVIEWER_SLUG` or `REVIEW_TIER_STANDARD_REVIEWER_SLUGS` that still names `anthropic/claude-sonnet-5.5` no longer matches the panel and should be updated; a `REVIEWER_POOL_FALLBACK_MODEL` repo variable still overrides the new default. A repo that keeps `anthropic/claude-sonnet-5.5` on its panel gets a fallback equal to its slot model, so the retry is dropped and the slot gets one attempt; set `REVIEWER_POOL_FALLBACK_MODEL` to another Claude model (for example `claude-haiku-5-5`) to keep the retry.

### For contributors

`.github/ai/claude_engine.json` sets `role_defaults.PANEL_REVIEWER.claude_model` to `claude-opus-5-5`, and `scripts/claude_engine.py` drops `PANEL_REVIEWER` from `SONNET_DEFAULT_ROLES`, so its built-in default is Opus too. The catalog entry in `scripts/codex_model_catalog.json` becomes `anthropic/claude-opus-5.5` (the pool slot reads its model from the slug, not the catalog, so an operator can still list `anthropic/claude-sonnet-5.5`), and `docs/codex-model-reference.md` is regenerated. `.github/workflows/opencode-live-smoke.yml` mirrors the new panel.
