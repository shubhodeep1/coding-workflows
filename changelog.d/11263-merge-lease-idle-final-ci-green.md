<!-- changelog: fixed -->
- **The merge-lease tick no longer releases a holder as idle minutes after its final CI passed.** Refs #10962, Refs #9983, Refs #10044 (issue #11263).

  - A holder past `MERGE_LEASE_IDLE_MINUTES` whose required checks are green on its head (pipeline head-gate success, required checks `ok`, named CI check `success`, no run still live) is kept and logs `MERGE_LEASE ... mode=tick outcome=held reason=holder_final_ci_green`; merge-resume merges it.
  - A CI run on the holder's head that completed within the idle time of now (so after the lease's `updated=`/`acquired=`) counts as activity and restarts the idle clock (`reason=holder_recent_run_completed`). Cancelled, skipped and startup_failure runs do not count.
  - Both the single-holder and the multi-holder tick apply the rule. No API call, env var or job is added; the TTL and the maximum hold still end every hold.

What this means for consumer repos: a PR holding the merge lease while its final CI waits in a saturated runner queue keeps its slot once that CI passes, instead of going to the back of the queue.
