<!-- changelog: fixed -->
- **The merge-lease queue no longer holds PRs that cannot take a turn.** Issue #11420 (Refs #11342, #11057, #10098). The lease grants only to ready waiters, so waiters stuck in these states kept `ai:merge-lease-wait` for days:
  - acceptance tests unmet;
  - a red `ci/final`;
  - a conflict with the base;
  - no final-CI run.

  They also inflated `MERGE_LEASE_QUEUE ... waiters=` and the verdict-wait alerts, and were escalated to a person by the stall poller after 24 hours. Now the merge-lease tick removes the wait label from such a waiter and logs `MERGE_LEASE ... outcome=handed_back reason=<class> route=<route>`. The review sweep or the final-CI sweep then picks the PR up (review, conflict resolve, final-CI repair or the missing final-CI run). The lease gate puts the label back once the PR is ready to merge again. `MERGE_LEASE_QUEUE` gains a trailing ` not_ready=<n>` field when any waiter was handed back. A waiter whose `ci/final` is still running, or whose final-CI run is queued or running (`ci/final` is absent until the run ends), a fork head, and the one waiter the tick just dispatched final CI for keep waiting as before. Grant rules are unchanged.

What this means for consumer repos: after the next `@stable` sync, not-ready PRs leave the merge-lease queue on their own and go back to the step that fixes them. `MERGE_LEASE_QUEUE_READY_ONLY_ENABLED=false` (default `true`, read by the helper) restores the old behaviour. It is not yet passed through the workflow `env:` blocks, so a repository variable does not reach it.
