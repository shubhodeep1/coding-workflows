<!-- changelog: fixed -->
- **The `STALL_LEASE_DEADLOCK_KICK_ENABLED` repository variable now takes effect.** Issue #11456. `orchestrate_poll.yml` forwards it to the poller and standalone stall-recovery steps, so setting it to `false` turns off the merge-lease / final-CI deadlock kick (issue #11087). While it is unset the kick stays on, as before.

What this means for consumer repos: nothing to do.
