<!-- changelog: fixed -->
- **The per-job call counter no longer reports reads made with the job's own token as `GH_PAT` use.** Refs #9887, #9888.

`gh_read` and its release-gate twin send polling reads with the job's `GITHUB_TOKEN`, which has its own allowance. They pass that token in `GH_TOKEN`, so the counter labelled each one `pat`. Release run 52194351475 printed `calls_by_token=pat:1510,github_token:0` for `e2e-smoke-test`, although its review wait fell back to `GH_PAT` only 27 times. Both readers now mark the job-token call with the existing `GH_CALL_COUNTER_TOKEN_KIND=github_token`. The retry with `GH_PAT` after a refused job-token read still counts as `pat`.

What this means for operators: `calls_by_token` in the `GH_PAT_BUDGET phase=end` lines now shows which jobs really use the account's 5,000 calls an hour. Totals and the number of API calls do not change.
