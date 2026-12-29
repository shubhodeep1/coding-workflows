<!-- changelog: fixed -->
- **A pull request no longer merges while its own must-fix review finding is still open.** When a review finds a must-fix problem in a file the review editor may not change, it opens a follow-up issue that is fixed on the PR's head branch. Nothing held the PR, though, so fun-token-multi-chain PR 1195 was squash-merged two minutes after its follow-up opened, and the fix then had no branch to land on. Now auto-merge, the deterministic-skip merge, the review-blocked judge, the clean same-head marker and the orchestrator's final project merge all wait while that follow-up issue is open. If the follow-up state cannot be read, they wait for that attempt too. The merge continues by itself: a fix merged into the head branch starts a new review, and the 30-minute sweep re-runs the review when the follow-up closes without a new commit.

| The numbers that matter | Value |
| --- | --- |
| Extra API calls per merge attempt | 1 issue list (plus 1 identity read only when a follow-up matches) |
| Extra API calls per sweep tick with held PRs | 1 GraphQL call per 100 follow-up issues |
| Sweep review re-runs per head | at most 3 |
| New variables | 0 (`REVIEW_UNREACHABLE_FOLLOWUP_ENABLED=false` turns the hold off, except on the orchestrator's final project merge and the deterministic-skip merge, whose workflow jobs do not pass the variable yet) |

What this means for operators: a consumer PR with an open must-fix follow-up stays open without `ai:ready-to-merge` until the follow-up closes. To release one by hand, close the follow-up issue. The security-hold sweep step now also runs when `SINGLE_ISSUE_SECURITY_PASS_ENABLED` is off, and only its must-fix part runs then.
