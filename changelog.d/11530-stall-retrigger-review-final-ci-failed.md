<!-- changelog: changed -->
- **Stall recovery now re-runs review/autofix once when a PR's final CI fails after its review passed.** Issue #11530 (unblock fix-up). Refs #11400.

  - The standalone stall recovery used to wait after a passed review and re-dispatch review/autofix only after a failed review run, so a PR whose final CI failed on a green-review head could not move without a person.
  - It now re-dispatches review/autofix on that head once per failed final CI run (`CI [pr:<n>]` workflow_dispatch run on the current head, completed with `failure`) and logs `STALL_RETRIGGER_REVIEW outcome=dispatched reason=final_ci_failed pr=<n> head=<sha> ci_run=<id>`. The run id is kept in the stall state, so the same failed run never triggers a second dispatch (`outcome=skipped reason=already_dispatched`). No new GitHub API call: the existing branch run listing now also returns each run's title.
  - Switch: `STALL_RETRIGGER_REVIEW_ON_FINAL_CI_FAILURE_ENABLED` (default on). `false` keeps the old behaviour; any other value that is not `true` also turns it off and prints a warning.

What this means for consumer repos: nothing to do. The case needs `REVIEW_FINAL_CI_WORKFLOW`; where it is empty the old behaviour stays.
