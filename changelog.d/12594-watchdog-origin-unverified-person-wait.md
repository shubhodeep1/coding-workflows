<!-- changelog: fixed -->
- **The pipeline watchdog no longer files a heal issue for an approval that only a person can unblock.** Refs #12541, #12542 (issue #12594).

  - When implement's preflight refuses an `/approved` with `origin_unverified`, the watchdog still repeats that approval once, because the issue's source may only have been briefly unreadable.
  - If the preflight refuses that repeat with `origin_unverified` again, the issue is now listed as waiting on a person (`approval_hold_origin_unverified`). Before, the watchdog filed a heal report, and that heal could only end as "build nothing". To clear the hold, fix the issue's origin footer or re-file the work.
  - Repeated refusals with any other reason still go to the heal report.

What this means for consumer repos: nothing to do.
