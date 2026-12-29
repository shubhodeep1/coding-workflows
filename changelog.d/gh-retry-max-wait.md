<!-- changelog: fixed -->
- **Closing a pull request no longer leaves its runs going when the GitHub API allowance is used up.** `gh_retry` in `scripts/gh_helpers.sh` slept up to 600 seconds for the rate-limit reset, so the 5-minute `cancel / cancel-active-runs` job of `cancel_on_pr_close.yml` was killed mid-sleep (run 51937223829, closed PR #12113) and the closed PR's runs kept using runners and API calls. `gh_retry` now honours `GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS` like `gh_api_retry`: when it is set and the wait is longer, it prints one warning and returns 75 without sleeping. The cancel and merge-train steps set it to 120. When the close run gives up, the step ends green with `CANCEL_ON_PR_CLOSE op=fetch_active_runs outcome=gave_up`, and the hourly cleanup now also cancels runs that GitHub returns without their closed PR's link, matched by branch, head repository and the PR's open window (`CANCEL_ON_PR_CLOSE op=sweep_unlinked`). Refs #12200.

| The numbers that matter | Value |
| --- | --- |
| Longest rate-limit sleep in the cancel job | 600 s before, 120 s now |
| Extra API calls on the hourly run | one GraphQL call per 50 branches with unlinked runs, none when there are none |

What this means for consumer repos: nothing to do. With `GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS` unset, `gh_retry` waits as before.
