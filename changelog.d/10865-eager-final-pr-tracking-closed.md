<!-- changelog: fixed -->
- **The poller no longer opens the eager final PR for an orchestrator project closed after the tick listed it.** Before creating the integration-to-default PR, `ensure_eager_final_pr` re-reads the tracking issue; when it is closed, no PR is created and the poller logs `EAGER_FINAL_PR_SKIPPED tracking_issue=<n> reason=tracking_closed`. The closure is remembered for the rest of the tick, so later create attempts skip without reading again, and the final-merge step treats the skip as a deferral rather than a failed merge attempt (no warning comment, no retry budget spent). An existing open final PR is still reused with no extra call, and a failed read creates the PR as before.

Refs #10865.
