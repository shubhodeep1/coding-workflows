<!-- changelog: fixed -->
- **A blocked item resumes soon after the fix-up it waits on closes.** Refs shubhodeep1/fun-token-multi-chain#1059 (issue #10984).

  - The unblock scan used to hold an item parked on an unblock fix-up until `UNBLOCK_JUDGE_RETRY_HOURS` (default 6) had passed since its newest wait marker, even after the fix-up had merged. Now, when the item's newest trusted marker is an open fix-up wait and the fix-up closed after it, the retry gate no longer holds the item, and it goes ahead of the oldest-first queue. The other gates (minimum blocked time, a running or recent judge run, one dispatch per tick) still apply. The dispatch log line gains `fixup_closed=<m>`.
  - The fix-up states come from one batched GraphQL query per tick, made only when a candidate waits on a fix-up. A failed read keeps the old gate and logs `UNBLOCK_SCAN ... outcome=fixup_states_unavailable`.

What this means for consumer repos: after the next `@stable` sync, items waiting on a merged unblock fix-up are re-judged on the next eligible poll tick. Setting `UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED=false` in the poll job's environment restores the old gate; it is not yet read from a repository variable.
