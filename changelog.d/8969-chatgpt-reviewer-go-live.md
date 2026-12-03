<!-- changelog: changed -->
- **ChatGPT account reviewer switched on with `gpt-6.2-astra`.** `.github/ai/chatgpt_pool.json` now ships `reviewer_slot_enabled: true` with model `gpt-6.2-astra`, so the review panel's `openai/gpt-6-luna` seat is served by `chatgpt/gpt-6.2-astra` on the ChatGPT account instead of OpenRouter.

Every repository that runs `review_autofix.yml` picks this up: coding-workflows from `promote-candidate` once this merges, consumer repos on the first `@stable` release that carries it. Lite-tier reviews now run the two account reviewers (Sonnet and ChatGPT), standard-tier reviews run those two plus two seeded OpenRouter draws, and full-tier reviews keep all five seats with ChatGPT in luna's place. When the account cannot be used the seat is skipped (`skipped_pool`), with no OpenRouter fallback; a lite review whose account reviewers both fail still runs one seeded OpenRouter reviewer. Each run's `reviewer-findings-<run_id>-<run_attempt>` artifact records which reviewer flagged each issue for the trial comparison.

| The numbers that matter | Value |
| --- | --- |
| ChatGPT reviewer model | `gpt-6.2-astra` (was `gpt-6.2-sol`, never live) |
| Reasoning effort | `xhigh` |
| Seat it replaces | `openai/gpt-6-luna` |
| Findings record retention | 30 days |

What this means for operators: to turn the ChatGPT reviewer off in one repository, set the repo variable `REVIEWER_CHATGPT_SLOT_ENABLED=false`; to turn it off everywhere, set `reviewer_slot_enabled` back to `false` in `.github/ai/chatgpt_pool.json`. Either restores `openai/gpt-6-luna` and the previous tier draws. Refs #8969.
