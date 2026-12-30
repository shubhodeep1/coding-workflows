<!-- changelog: added -->
- **Polling reads can use the read-only GitHub App token first, behind a switch that ships off.** Refs #12405 (Phase 1, step 5 of `docs/plans/github-app-read-allowance-plan.md`). With `GH_APP_READ_ENABLED` set to `true` and a token fetched by `scripts/gh_app_read_token.sh`, `gh_read` in `scripts/gh_helpers.sh` and its release-gate twin in `scripts/comprehensive_test_and_release_gh_api.sh` try the App token before the job token and GH_PAT. A refused App token (401 or permission 403) is switched off for the rest of the job, a rate-limited one until its reset time, and a 404 or any other error moves on to the next token for that call only. A token close to expiry is refreshed once, even with many callers at the same time. Writes, GraphQL, `gh api user`, repository variables and secrets stay on GH_PAT, and an App rate limit never opens the GH_PAT breaker. A failure of the App token logs `GH_READ_FALLBACK ... token=app`.

| The numbers that matter | Value |
| --- | --- |
| Default | off (`false`, set in both helpers) |
| Extra API calls or files read with the switch off | 0 |
| Names, return codes and existing log lines changed | none |

What this means for operators: nothing changes until a later step of the project sets `GH_APP_READ_ENABLED` and fetches the token in the workflows.
