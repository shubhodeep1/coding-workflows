<!-- agents: section="Stable log prefixes (contractual)" -->
- `RECLARIFY_UNROUTED` pending-run fields (issue #11041, `detect_unrouted_blocked_comments` and `_unrouted_pending_issue_run` in `scripts/orchestrate_poll_process.sh`):
  - `issue= comment= outcome=skip reason=run_pending run=<id>`: a run for the issue that is queued, in progress, waiting, requested or pending, and whose title ends in `[issue:<n>]`, still exists. Nothing is posted this tick.
  - `issue= comment= reason=run_lookup_failed outcome=lookup_failed_flagging`: the `actions/runs` read failed. The issue is flagged as before (fail open).
  - `issue= comment= reason=run_pages_truncated outcome=lookup_failed_flagging`: the 3-page cap was reached while `total_count` says more runs exist, so the lookup was cut short. The issue is flagged as before (fail open). The read's `created` filter is `<reply>..<reply+30m>` (`>=<reply>` if the date arithmetic fails).
  - `reason=command_unrouted` now also covers a reply that starts with `/answer` or `/approved`.
  - `RECLARIFY_UNROUTED_PENDING_RUN_CHECK=false` (default `true`) turns the check off. It is read from the job environment only; `.github/workflows/orchestrate_poll.yml` does not pass it on from a repository variable yet.
