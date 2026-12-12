<!-- changelog: changed -->
- **A merge-lease holder whose final-CI run already has a failed job gives up the lease right away.** Before this, the holder kept the slot until the whole run finished, which could take hours with a full runner queue.

  - `_merge_lease_pr_eligible` (`scripts/pr_checks_lib.sh`) now revokes a holder with reason `final_ci_job_failed` in this case: its newest final-CI run on the current head (`CI [pr:<n>]` or `CI [pr:<n>] [delta]`) is still running, and that run already has a completed job with conclusion `failure`. Failures of the `lint` and `final-ci-failed` jobs do not count. The tick then writes the hard skip entry `revoked_final_ci_job_failed` and grants the slot to the next waiter, priority lane first.
  - The run is left to finish, so its `final-ci-failed` job still sends the PR back to review with the full list of failing tests.
  - The check makes one `actions/runs/<id>/jobs` read per check of a holder whose run is still running. Only a failed-job verdict is cached, per run id and attempt; a no-failure verdict is read again on each check. If that read fails or the result is unclear, the holder keeps the lease. Concluded, cancelled and `startup_failure` runs are handled as before.
  - New switch `MERGE_LEASE_EARLY_JOB_FAILURE_RELEASE`, default `true`. It is a script default only and is not yet a repository variable. Setting it to `false` restores the old behaviour.

What this means for consumer repos: this only applies where the merge lease reads the head's runs listing, which happens when a required CI check is set (`AUTO_MERGE_REQUIRED_CI_CHECK`). Refs #10963
