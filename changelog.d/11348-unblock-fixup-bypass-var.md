<!-- changelog: fixed -->
- **`UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED` can now be set as a repository variable.** Refs #10984 (issue #11348).

  - `orchestrate_poll.yml` forwards `vars.UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED` (default `true`) in every step that runs the unblock scan. `false` restores the plain `UNBLOCK_JUDGE_RETRY_HOURS` gate for items waiting on a closed fix-up. Leaving it unset keeps the bypass on, as before.

What this means for consumer repos: after the next `@stable` sync, a consumer can turn the closed fix-up bypass off by setting the repository variable `UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED=false`, without editing the workflow.
