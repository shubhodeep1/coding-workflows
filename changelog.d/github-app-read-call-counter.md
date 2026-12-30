<!-- changelog: added -->
- **The per-job gh call counter now counts calls made with the read-only GitHub App token as `app`.** Refs #12405 (Phase 1, step 6 of `docs/plans/github-app-read-allowance-plan.md`). `gh_read`'s App calls are tagged `app`, and with `GH_APP_READ_ENABLED` set to `true` the counter also recognises the App token by comparing the token in use with the token file from `scripts/gh_app_read_token.sh`, so the release-gate twin's App calls count too. The `GH_PAT_BUDGET phase=end` line's `calls_by_token=` value gains a trailing `app:<n>` pair, and the daily GH_PAT budget report gains a trailing `App` column. The token is never written to the counter log.

| The numbers that matter | Value |
| --- | --- |
| Files read with the switch off | 0 |
| Extra API calls | 0 |
| Field names, kind order and `calls_by_token=unknown` changed | none |

What this means for operators: `app:0` appears at the end of `calls_by_token` until the App token is switched on; existing log readers keep working.
