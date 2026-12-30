<!-- changelog: added -->
- **A job-side helper can fetch the read-only GitHub App token, behind a switch that ships off.** Refs #12405 (Phase 1, step 4 of `docs/plans/github-app-read-allowance-plan.md`). `scripts/gh_app_read_token.sh fetch` asks the Claude pool broker for the token once, with a 5-second limit, masks it, and keeps it with its expiry in a private folder under the runner's temp directory; `refresh` renews it near expiry, at most once every 5 minutes and once for parallel callers; `cleanup` deletes the folder. The helper never fails a job and never logs the token.

| The numbers that matter | Value |
| --- | --- |
| Default | off (`GH_APP_READ_ENABLED=false`, set in the helper) |
| Broker requests per job | at most 2 |
| Workflows that call it today | none (Phase 3 adds the steps) |

What this means for operators: nothing changes yet. No workflow runs the helper, and the switch is off.
