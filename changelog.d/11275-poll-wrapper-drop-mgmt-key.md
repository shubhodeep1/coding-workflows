<!-- changelog: fixed -->
- **The consumer `ai-orchestrate-poll.yml` wrapper no longer forwards the coding-workflows-only `OPENROUTER_MGMT_KEY`.** Consumer tests that pin the forwarded secrets pass again after the next sync; the OpenRouter spend alert in coding-workflows is unaffected because it still receives the key through `secrets: inherit`. Refs #11275
