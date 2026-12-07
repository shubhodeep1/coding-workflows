<!-- changelog: changed -->
- **The review panel's OpenAI seat moves from `openai/gpt-6.2-astra` to `openai/gpt-6.2-sol` on OpenRouter, about 4 times cheaper per token.** `REVIEWER_MODELS` in `.github/workflows/review_autofix.yml` is now `anthropic/claude-opus-5.5`, `z-ai/glm-5.3-flash` and `openai/gpt-6.2-sol`.

Astra's first day as the OpenAI seat, 2026-12-06, cost $141.29 on OpenRouter for 352 calls (about $0.40 a call) from this repository's own review runs, a run rate of about $13,000 to $17,000 per 30 days. Most of that is input tokens: reviewer prompts average about 171K tokens a call. Sol keeps the same 1.05M-token window at a quarter of astra's price. The sole-reviewer rescue (a lite-tier pass that is skipped or overflows its context window) now runs on `openai/gpt-6.2-sol` too. A failed Sol slot fails back to `openai/gpt-6-sol` (`scripts/reviewer_failback_chains.json`); the `openai/gpt-6.2-astra -> openai/gpt-6.2-sol` chain stays for repos that pin astra in `REVIEWER_MODELS`.

| The numbers that matter | Value |
| --- | --- |
| `openai/gpt-6.2-astra` price per 1M tokens (input / output / cached input) | $8 / $40 / $0.40 |
| `openai/gpt-6.2-sol` price per 1M tokens (input / output / cached input) | $2 / $10 / $0.10 |
| Astra OpenRouter spend, 2026-12-06 (partial day) | $141.29, 352 calls |
| Expected OpenAI-seat spend on Sol | about $100 to $140 per day |

What this means for operators and consumer repos: this repository's own reviews (which run `review_autofix.yml@promote-candidate`) move from astra to Sol as soon as `promote-candidate` follows `main`. Consumer repos never ran astra: the `stable` tag still carries the `openai/gpt-6-luna` seat. On the next `@stable` release that includes this change, their OpenAI seat moves from Luna to Sol, not to astra. That costs more than Luna ($0.10 / $0.50 per 1M tokens) but about a quarter of what astra would. This is a stopgap until the ChatGPT account pool can run the seat. Its Codex access token is blocked on OpenAI support. A repo variable `REVIEW_TIER_LITE_REVIEWER_SLUG` or `REVIEW_TIER_STANDARD_REVIEWER_SLUGS` that names `openai/gpt-6-luna` (the seat consumers have today) or `openai/gpt-6.2-astra` no longer matches the panel and should be changed to `openai/gpt-6.2-sol`; otherwise the unknown pin fails open to the full panel. `.github/ai/chatgpt_pool.json` is unchanged and its `replaces` is still `openai/gpt-6-luna`, so a repo that turns the ChatGPT reviewer slot on must set `REVIEWER_CHATGPT_REPLACES` (or `replaces` in its own `.github/ai/chatgpt_pool.json`) to `openai/gpt-6.2-sol`; otherwise the swap logs `replaces_not_in_panel` and the slot stays off.

### For contributors

Reviewer health and findings metrics are keyed by slug, so the seat starts a fresh history under `openai/gpt-6.2-sol`. The rescue in `scripts/review_run_reviewers.sh` (`run_reviewer_pass`) uses the safe name `openai_gpt-6_2-sol` for its status file. The `scripts/codex_model_catalog.json` descriptions for both slugs are updated; `docs/codex-model-reference.md` does not change. `.github/workflows/opencode-live-smoke.yml` mirrors the new panel.
