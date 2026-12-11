<!-- changelog: fixed -->
- **A merge-lease-waiting PR with a green review gate and no final CI no longer stalls until a human steps in.** Issue #11087 (unblock fix-up for #10944).

  - A PR labelled `ai:merge-lease-wait` waits for a `ci/final` status on its head, but nothing started that final CI unless the PR went through one lease path. Standalone stall recovery then counted every refused merge (`base_not_fresh`, `checks_incomplete`) until it escalated to `ai:needs-human`.
  - Stall recovery now counts a branch update the merge lease already allowed (or a lease-gated update of a branch whose CI workflow is behind its base, or the base update that answers a refused final-CI dispatch) as progress, or else starts the missing final CI once per head, and does not count that pass. It never updates a branch outside the merge lease and never starts final CI twice in one pass. A failed read, update or dispatch still counts, so escalation is still reachable. Each pass logs `STALL_LEASE_DEADLOCK pr= head= action=base_sync|final_ci|none reason=`.
  - A review retrigger stopped by the fresh-push, queue or phase-cap guards now logs its reason in `STALL_REVIEW_RETRIGGER_SKIP`.
  - Switch: `STALL_LEASE_DEADLOCK_KICK_ENABLED` (default `true`), read from the poller's environment. No workflow passes it yet, so a repository variable of that name has no effect until `orchestrate_poll.yml` forwards it; set it to `false` in the poller step's environment to keep the old counting.

What this means for consumer repos: nothing to do. After the next `@stable` sync, a lease-waiting PR whose head has no final CI gets its base synced or its final CI started by stall recovery instead of being escalated. The kick needs `REVIEW_FINAL_CI_WORKFLOW`; without it the old behaviour stays.
