<!-- changelog: fixed -->
- **The unblock judge's heal report finds a long-held item's failed run.** Refs shubhodeep1/tele-funtoken-msg-scoring#6797 (issue #11642).

  - The `heal_report` op of `scripts/unblock_judge.sh` picks failed runs from one listing of the newest 100 Actions runs. In a busy repository the failed validation run falls out of that window, so the report named no run, failed with `reason=runs_unavailable`, skipped the hold request and paged a WARNING on every judge round.
  - Now, only when that listing matches no failed run, the judge reads the run ids linked from the item's body and comments (this repository only, newest first with the pipeline account's links counted newest, at most 10 candidates, ids already in the listing skipped without a read, at most 5 reads) one by one and builds the payload again. A fetched run is kept only when its id, repository and head repository match (never a fork run), and `select_failed_runs` still keeps only failed, timed-out or cancelled runs whose title matches the item, so a link is never proof by itself.
  - New helper subcommand `workflow_failure_heal.py linked-run-ids`. New log line `UNBLOCK_JUDGE item= op=heal_report issue= label= runs_fallback=linked fetched=<n> matched=<n>`. A fetch error skips that run; when none matches, the existing `runs_unavailable` path is unchanged.

What this means for consumer repos: nothing to do. A heal report that would have failed now costs up to 5 extra single-run reads; a report whose listing matches costs the same as before.
