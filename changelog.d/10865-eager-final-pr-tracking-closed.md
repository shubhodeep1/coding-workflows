<!-- changelog: fixed -->
- **The poller no longer opens the eager final PR for an orchestrator project closed after the tick listed it.** Before creating the integration-to-default PR, `ensure_eager_final_pr` re-reads the tracking issue once; when it is closed, no PR is created and the poller logs `EAGER_FINAL_PR_SKIPPED tracking_issue=<n> reason=tracking_closed`. An existing open final PR is still reused with no extra call, and a failed read creates the PR as before.

Refs #10865.
