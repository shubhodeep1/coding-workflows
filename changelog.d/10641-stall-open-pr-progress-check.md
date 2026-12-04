<!-- changelog: changed -->
- **An open linked pull request no longer holds a stalled issue forever when the PR is red or idle.** Issue #10641.

  - Early-phase stall recovery (`auto_approve`, `retrigger_plan`, and the other early actions) used to skip, without counting, whenever the issue had an open linked PR that was not conflicting and had no changes-requested review. A PR with a failing review gate and no activity therefore stalled its issue with no escalation (binance-blessings#822 was skipped 172 times).
  - The skip now holds only while the PR is progressing: no failed required check on its head (`CI`, `lint`, the `review / gate` check-run and the rest of `ORCH_FINAL_MERGE_REQUIRED_CHECKS`; a failed review gate that a newer pipeline `ai-review/head-gate` success supersedes does not count), and activity within `STALL_OPEN_PR_IDLE_HOURS` (default 12). A failing pipeline-owned PR gets one review/autofix dispatch per head; any other failing or idle PR counts the stall attempt, so the existing ladder escalates.
  - The stall judge and the unblock judge now see the open PR's head SHA, gate state and last activity, so they cannot rule "no PR diff".
  - Switch: `STALL_OPEN_PR_PROGRESS_CHECK_ENABLED` (default `true`). Set it to `false` to keep the old skip.

What this means for consumer repos: after the next `@stable` sync, an issue whose open PR is red or idle gets an autofix dispatch or reaches the existing stall escalation instead of being skipped every tick. Set the repository variable `STALL_OPEN_PR_PROGRESS_CHECK_ENABLED` to `false` to keep the old behaviour, or `STALL_OPEN_PR_IDLE_HOURS` to change the idle threshold.
