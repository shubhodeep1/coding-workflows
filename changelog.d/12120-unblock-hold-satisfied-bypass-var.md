<!-- changelog: fixed -->
- **`UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED` can now be set as a repository variable.** Refs #11531 (issue #12120).

  - `orchestrate_poll.yml` forwards `vars.UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED` (default `true`) in every step that runs the unblock scan. `false` restores the plain `UNBLOCK_JUDGE_RETRY_HOURS` gate for items waiting on a met `workflow_run` or `pr_on_branch` hold. Leaving it unset keeps the bypass on, as before.

What this means for consumer repos: after the next `@stable` sync, a consumer can turn the met-hold bypass off by setting the repository variable `UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED=false`, without editing the workflow.
