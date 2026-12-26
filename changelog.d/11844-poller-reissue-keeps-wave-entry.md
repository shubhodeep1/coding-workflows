<!-- changelog: fixed -->
- **The poller's `close_and_reissue` now points the wave entry at the replacement issue in the same tick.** Refs #11844.

  - The review-blocked judge's `close_and_reissue` arm in `scripts/orchestrate_poll_process.sh` looked up the wave entry by comparing the numeric `github_issue` from `check-wave-status` with a string, so it never matched. The entry stayed on the closed issue, and the wave judge filed a second issue for the same work in the same tick (project 6911, poller run 51389581060: #6978 was reissued as #7001, then duplicated as #7002).
  - The arm now links the replacement through `adopt_review_blocked_reissue_successor`, the helper the next tick's `RB_REISSUE_ADOPTION` already uses. The entry gets the replacement's number with status `pending`, and `issue_number_map` follows.
  - If the link fails (no wave entry, replacement already tracked, or a state write failure), or the replacement's number cannot be read from the create output, the poller prints a `::warning::` naming both issues (`reason=no_wave_entry|already_tracked|state_write_failed|replacement_number_unparsed`) and skips the wave judge for that project this tick. The warning says whether the next tick can link the replacement.
  - `RB_REISSUE_ADOPTION` now also considers a wave predecessor that is still open but carries `ai:closed`, which is how `close_and_reissue` leaves it, so a link the arm could not make after a state write failure is made on the next tick.

What this means for consumer repos: nothing to do.
