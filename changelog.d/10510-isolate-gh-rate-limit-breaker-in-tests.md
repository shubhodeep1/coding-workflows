<!-- changelog: fixed -->
- Tests now pin `GH_RATE_LIMIT_BREAKER_FILE` to a file of their own, so a rate-limit breaker line that an earlier test left in `/tmp` can no longer skip optional `gh` calls in a later test. This made `test_acceptance_fetch_reads_the_newest_trusted_plan_comment` fail in CI. Production behaviour is unchanged. Refs #10510
