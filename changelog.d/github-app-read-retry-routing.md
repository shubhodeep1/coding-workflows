<!-- changelog: added -->
- **`gh_retry` can send plain reads through the job token, behind a switch that ships off.** Refs #12405 (Phase 2, step 8 of `docs/plans/github-app-read-allowance-plan.md`). With the repository variable `GH_RETRY_READ_ROUTING_ENABLED` set to exactly `true`, `gh_retry` in `scripts/gh_helpers.sh` runs a plain same-repo read (`gh api` GET, `pr|issue|run|workflow view|list`, `pr checks`) through `gh_read --same-repo-only`, which tries the job token first and falls back to GH_PAT once. Writes, GraphQL, `gh api user`, `rate_limit`, repository variables and secrets, header reads and any call that brings its own token stay on today's path. A rate limit on the job token never opens the GH_PAT breaker; only a refused PAT does, as today.

| The numbers that matter | Value |
| --- | --- |
| Default | off (`false`, set in the helper) |
| Extra API calls with the switch off | 0 |
| Breaker names, files and log lines changed | none |

What this means for operators: nothing changes until the switch is turned on. `GH_RETRY_READ_ROUTING_ENABLED` and `GH_APP_READ_ENABLED` are classified as owner-controlled rollout switches in `.github/ai/consumer_activation_gates.json`, so no consumer decision step opens for them.
