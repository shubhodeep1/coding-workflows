<!-- changelog: fixed -->
- **A merge-lease holder whose final CI failed only on infrastructure keeps its slot through the one re-run.** Refs #10440, Refs #11417, Refs #11331 (issue #11419).

  - When a holder's full final-CI run fails at attempt 1 with a runner-shutdown, action-resolution, checkout-fetch, abandoned-job or budget-timeout verdict (`ci_cancelled_rerun.py classify-run`, the list `review_final_ci_failed.sh` defers on), the merge-lease tick keeps the holder and logs `MERGE_LEASE ... outcome=held reason=final_ci_infra_rerun` instead of `revoked_final_ci_failed`, while the review sweep's one re-run of the failed jobs is pending or running. It merges if the re-run passes.
  - A failed re-run (attempt 2), a test failure, any other verdict or any unclear read revokes as before; waiters are unchanged. The hold ends after `MERGE_LEASE_IDLE_MINUTES` from the failed run if no re-run comes, and the TTL and maximum hold still apply.
  - New switch `MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED` (default `true`; `false` restores today's revocation). New log prefix `MERGE_LEASE_INFRA_RERUN_HOLD`. One classifier call per held holder per tick while the hold lasts, no new job; both merge-train release ticks (`orchestrate_poll.yml`, `cancel_on_pr_close.yml`) stage the classifier and forward the switches.

What this means for consumer repos: nothing changes (the hold runs only in shubhodeep1/coding-workflows, where the sweep re-runs failed final CI jobs).
