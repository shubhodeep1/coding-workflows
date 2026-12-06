<!-- changelog: fixed -->
- **The review panel drops `minimax/minimax-m3` and `google/gemini-3.1-flash-lite`, so review jobs stop running out of memory.** On the five-model panel, `opencode` reached 11 to 12.8 GB of a 16 GB runner and review jobs died with exit 143 or "runner lost communication". `REVIEWER_MODELS` in `.github/workflows/review_autofix.yml` is now `anthropic/claude-sonnet-5.5`, `z-ai/glm-5.3-flash` and `openai/gpt-6-luna`; `opencode-live-smoke.yml` matches. The standard tier asks for four reviewers and now runs the whole three-model panel. A repo that pins `REVIEW_TIER_LITE_REVIEWER_SLUG` or `REVIEW_TIER_STANDARD_REVIEWER_SLUGS` to a removed model falls back to the full panel, as with any unknown slug.

What this means for consumer repos: reviews run on three reviewers after the next `@stable` sync. Nothing to change unless you pinned a tier slug to one of the removed models.

Refs #10708.
