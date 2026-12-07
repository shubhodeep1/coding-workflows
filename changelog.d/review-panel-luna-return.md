<!-- changelog: changed -->
- **The review panel's OpenAI seat returns to `openai/gpt-6-luna` on OpenRouter, from `openai/gpt-6.2-sol`.** `REVIEWER_MODELS` in `.github/workflows/review_autofix.yml` now reads `anthropic/claude-opus-5.5`, `z-ai/glm-5.3-flash`, `openai/gpt-6-luna`, and the sole-reviewer rescue in `scripts/review_run_reviewers.sh` runs on Luna again.

Sol held the seat for part of 2026-12-07, after Astra. Luna lists at $0.10 / $0.50 per 1M input / output tokens on OpenRouter, against $2 / $10 for Sol, and it was the seat before the 2026-12 panel trim, when it cost $1 to $14 a day across the whole account. The ChatGPT-account reviewer slot (`.github/ai/chatgpt_pool.json`) is unchanged and stays off.

| The numbers that matter | Value |
| --- | --- |
| `openai/gpt-6-luna` price per 1M tokens (input / output / cached input) | $0.10 / $0.50 / $0.01 |
| `openai/gpt-6.2-sol` price per 1M tokens (input / output / cached input) | $2 / $10 / $0.10 |
| Luna OpenRouter spend, 2026-11-30 to 2026-12-06 | $1.28 to $13.74 a day |

What this means for operators and consumer repos: this repository's own reviews move to Luna as soon as `promote-candidate` follows `main`. Consumer repos already review with Luna on `stable`, so the next promotion keeps them there. Reviewer health and findings metrics are keyed by slug, so the seat resumes Luna's history.

### For contributors

`scripts/reviewer_failback_chains.json` keeps `openai/gpt-6.2-astra -> openai/gpt-6.2-sol` and `openai/gpt-6.2-sol -> openai/gpt-6-sol` for operator overrides; Luna's own chain (`openai/gpt-6-luna -> openai/gpt-5.6-luna`) is unchanged.
