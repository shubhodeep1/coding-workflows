<!-- changelog: fixed -->
- **The review sweep now also catches a desynced pull request that never reaches the review-round cap.** Refs #10385, #10123 (issue #10734).

  - Each sweep tick checks up to `PR_HEAD_DESYNC_IDLE_MAX_PER_TICK` (default `10`) open pipeline PRs (`ai/issue-*` or `orchestrator/*`, same repo, no `ai:needs-human`) that have not been updated for `PR_HEAD_DESYNC_IDLE_HOURS` (default `6`): one branch read compares the branch tip with the PR's recorded head. A PR is checked at most once per that many hours for the same head.
  - A confirmed desync gets the same "update branch" resync, or the same comment, `ai:needs-human` label and alert, as a round-capped PR, and is not dispatched on its stale head, on that tick or any later one, until its recorded head moves. Log lines from this pass carry `trigger=idle`, and each tick logs one `REVIEW_SWEEP_HEAD_DESYNC outcome=idle_pass` summary.
  - Set either variable to `0`, or `PR_HEAD_DESYNC_GUARD_ENABLED` to `false`, to turn the idle pass off.

What this means for consumer repos: nothing yet; the review sweep runs only in coding-workflows.
