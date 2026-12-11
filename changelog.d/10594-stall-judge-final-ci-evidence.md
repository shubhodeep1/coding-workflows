<!-- changelog: fixed -->
- **The stall judge no longer calls a PR with a red final CI "green", and no longer escalates while final CI is still running.** Refs #10453 (incident: issue #10515, PR #10518; issue #10594).

  - The judge's diagnostics now carry the linked PR's labels (`linked_pr.labels`) and the final-CI state of the PR's current head (`final_ci`: `none`, `pending`, `success`, `failure` or `cancelled`, with the run id), read from the branch run listing the judge already makes. No new GitHub API call.
  - While that final CI run is queued or running (and not past the wedged-queued cutoff), `escalate_human` and `close_and_reissue` are held: the judge comment posts, nothing is dispatched and no attempt is counted (`STALL_RECOVERY ... reason=stall_final_ci_pending`).
  - When the judge escalates with a failed or cancelled final CI, the "Stall recovery: human input needed" comment and the CRITICAL alert name the run and link it.
  - A change of the final-CI state re-asks the judge instead of replaying a cached verdict.
  - Rides on the existing `STALL_JUDGE_LIVE_REVIEW_RUNS_ENABLED` switch (default `true`); `false`, or a failed listing, leaves the diagnostics unchanged.

What this means for consumer repos: nothing to configure. Final-CI evidence appears only where the poller's final-CI workflow is set (`REVIEW_FINAL_CI_WORKFLOW`) and final CI runs are named `CI [pr:<n>]`; elsewhere `final_ci` is absent or `none`, as before.
