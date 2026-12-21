<!-- changelog: fixed -->
- **Stall recovery no longer escalates a green PR that is only waiting in a deep but moving merge-lease queue.** Refs #10886, Refs #10963 (issue #11057).

  - When the `ai:merge-lease-wait` label is older than `STALL_MERGE_LEASE_WAIT_MAX_MINUTES`, the poller now checks the newest merge into the PR's base (one REST read per base per poller run, cached, failed reads included) and keeps the hold while that merge is at most `STALL_MERGE_LEASE_QUEUE_STALL_MINUTES` (default `360`) old. It logs `STALL_MERGE_LEASE_HOLD_KEPT` once per PR per run.
  - `STALL_MERGE_LEASE_WAIT_HARD_MAX_MINUTES` (default `10080`, 7 days) caps the extension, so a PR the lease never picks up still surfaces. A stalled queue or a failed read lapses the hold as before; `STALL_MERGE_LEASE_HOLD_LAPSED` gains a trailing `queue_progress_minutes=<q|unknown>` field.

What this means for consumer repos: nothing to configure. A PR waiting behind a busy but moving merge-lease queue stays held instead of turning into `ai:needs-human`. `STALL_MERGE_LEASE_QUEUE_STALL_MINUTES=0` restores the previous behaviour, but both new variables are read only from the job environment of the reusable poller workflow: `.github/workflows/orchestrate_poll.yml` does not forward them from repository variables, so a consumer repo cannot set them yet.
