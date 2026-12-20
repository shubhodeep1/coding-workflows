<!-- changelog: fixed -->
- **A promote cycle that is still progressing keeps its freeze past 48 hours.** Refs #11242

  - Two cycles in a row (verifying runs #10719 and #11209) were abandoned because the promote-candidate follower deleted the `promote-cycle-frozen` tag at `PROMOTE_CYCLE_FREEZE_MAX_SECS` (48 h) while the cycle was still running, so nothing was promoted.
  - Past that age the follower now checks the cycle that owns the freeze. While the pipeline account has commented on its tracking issue within `PROMOTE_CYCLE_FREEZE_IDLE_SECS` (default 6 h), while one of the cycle's wave PRs or its final PR was updated within that window (the poller posts no comment while its state is unchanged), or while the cycle cannot be read, the freeze is kept (`PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended`). An idle or missing cycle still releases it.
  - `PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS` (default 96 h) deletes any freeze, whatever its cycle does. Setting it at or below `PROMOTE_CYCLE_FREEZE_MAX_SECS` restores the old behaviour.
  - One WARNING alert is sent when a freeze is extended, and one CRITICAL alert before the hard limit deletes it. A new `PROMOTE_CYCLE_FREEZE_AGE` log line records each decision.

What this means for consumer repos: nothing; the follower runs only in the workflow source repository.
