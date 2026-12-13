<!-- changelog: fixed -->
- **A merge-lease waiter parked on an unchanged head is recovered once.** Refs #10856 (issue #11227).

  - When the poller's standalone `attempt_merge` is refused with `lease_wait`, `_merge_lease_waiter_recovery` (`scripts/pr_checks_lib.sh`) dispatches the missing final CI once per PR head (head-gate `success`, no `ci/final`), so a waiter can become ready for the lease tick's ready-first grant.
  - An `expired_unparked` or `revoked_idle_unparked` skip entry whose head has had a pipeline head-gate and `ci/final` at `success` for 2 x `MERGE_LEASE_MAX_HOLD_MINUTES` becomes the soft `waiter_recovery` once; the grant turns it into the hard `waiter_recovered`, so the same head is not recovered twice while that marker is among the newest 50 skip entries. A `success` re-posted on the unchanged head does not restart the wait.
  - New log prefix `MERGE_LEASE_WAITER_RECOVERY`; off switch `MERGE_LEASE_WAITER_RECOVERY_ENABLED` (default `true`). With the switch off, every existing lease, release and merge path is unchanged.

What this means for consumer repos: nothing to do; set the repository variable `MERGE_LEASE_WAITER_RECOVERY_ENABLED=false` to turn the recovery off.
