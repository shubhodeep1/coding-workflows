<!-- changelog: changed -->
- **Standalone stall recovery no longer re-dispatches a review for a PR that is settling.** Refs #10503.

  - Before the standalone stall ladder acts with `retrigger_review` on an `ai:done` issue's PR, it now skips the action for this poll when, for the PR's current head, the newest trusted `ai:single-issue-security-pass:v1` marker is `status=pending` and a `Security Audit (PR #<n>)` run is queued or running (or the marker is younger than `STALL_SECURITY_PASS_WAIT_MAX_MINUTES`, default 180), or a review run on that head succeeded less than `STALL_RECENT_REVIEW_GRACE_MINUTES` (default 30) ago.
  - The skip is logged as `STALL_SKIP issue=<n> reason=security_pass_pending|recent_review_success pr=<n> head=<sha> detail=<token> phase=ai:done action=none requested_action=retrigger_review`, plus the existing `STALL_REVIEW_RETRIGGER_SKIP ... path=standalone` line. No recovery budget is spent.
  - Markers count only when written by the pipeline's own login. The guard reads the PR's last 20 comments through the existing batched candidate-details GraphQL query and the run listings the poller already loads, so a stalled issue costs no extra API request. Any unreadable input fails open to the previous behaviour.

What this means for consumer repos: after the next `@stable` sync, a PR whose review just passed or whose security audit is still pending is no longer reviewed again by stall recovery. Set either repository variable to `0` to turn that guard off.
