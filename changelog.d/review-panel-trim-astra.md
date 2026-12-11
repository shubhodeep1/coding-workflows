<!-- changelog: changed -->
- **The review panel drops from five reviewers to three, and its OpenAI seat moves from `openai/gpt-6-luna` to `openai/gpt-6.2-astra`.** `REVIEWER_MODELS` in `.github/workflows/review_autofix.yml` is now `anthropic/claude-sonnet-5.5`, `z-ai/glm-5.3-flash` and `openai/gpt-6.2-astra`.

`minimax/minimax-m3` and `google/gemini-3.1-flash-lite` leave the panel. In the 198 review rounds from 2026-12-01 to 2026-12-05 where all five reviewers ran, removing both would have lost 2 of 275 `must-fix` or applied findings and no blocker or high-severity finding. Gemini's lone findings were mostly non-actionable (156 of 174). The OpenAI seat moves to `openai/gpt-6.2-astra` on OpenRouter. When a one-reviewer (lite tier) pass is skipped or overflows its context window, the rescue retry now runs on `openai/gpt-6.2-astra` instead of `openai/gpt-6-luna`. A failed astra slot fails back to `openai/gpt-6.2-sol` (`scripts/reviewer_failback_chains.json`). The standard tier still asks for four reviewers, so with a three-model panel it runs all three.

| The numbers that matter | Value |
| --- | --- |
| Panel size | 5 to 3 |
| `minimax/minimax-m3` + `google/gemini-3.1-flash-lite` OpenRouter spend, 2026-11-05 to 2026-12-04 | $1,288 |
| `openai/gpt-6.2-astra` price per 1M tokens (input / output / cached input) | $8 / $40 / $0.40 |
| `openai/gpt-6-luna` price per 1M tokens (input / output / cached input) | $0.10 / $0.50 / $0.01 |
| Estimated astra reviewer spend at Luna's 30-day token volume | about $14,000 to $15,000 per 30 days |

What this means for operators and consumer repos: after the next `@stable` sync every repo reviews with the three-model panel. OpenRouter reviewer spend goes up overall, because astra costs about 60 to 70 times Luna for the same tokens. `.github/ai/chatgpt_pool.json` is unchanged: its `replaces` slug is still `openai/gpt-6-luna`, which is no longer on the panel, so turning the ChatGPT account slot on logs `REVIEWER_CHATGPT: switch=on swap=skipped reason=replaces_not_in_panel` and astra keeps running on OpenRouter.

### For contributors

`scripts/codex_model_catalog.json` gains `openai/gpt-6.2-astra` and `openai/gpt-6.2-sol` entries (the failback lookup only accepts catalog slugs), and `docs/codex-model-reference.md` is regenerated. `.github/workflows/opencode-live-smoke.yml` mirrors the new panel. The sole-reviewer rescue in `scripts/review_run_reviewers.sh` (`run_reviewer_pass`) uses the safe name `openai_gpt-6_2-astra` for its status file, matching the `tr '/.:' '___'` naming of panel slots.
