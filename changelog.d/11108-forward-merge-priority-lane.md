<!-- changelog: fixed -->
- **Forward-merge PRs from `stable` into `main` now rank first in the review sweep and final-CI priority lane, as they already do in the merge-lease queue.** Refs #11095 #9814 (issue #11108).

  - Before, the priority lane (#10048) gave priority only to an `ai/issue-<M>` head whose linked issue carries a priority label, so a release-blocking forward merge (`auto/forward-merge-stable-*`) waited behind queued priority reviews (`PRIORITY_LANE pr=<n> outcome=deferred reason=priority_run_queued`) for up to `PRIORITY_LANE_MAX_DEFER_MINUTES` per review round.
  - A same-repository head that starts with a `MERGE_LEASE_PRIORITY_HEAD_PREFIXES` entry (default `auto/forward-merge-stable-`) is now priority and logs `PRIORITY_LANE pr=<n> outcome=first reason=verified_label`. A queued review, security-audit or CI run for it holds other dispatches back like any other priority run. A fork head never gets priority; an unknown fork state or a head-name mismatch gives none.
  - The lane and `_merge_lease_order_key` read the prefixes from one helper, `_merge_lease_priority_head_prefixes`, so they cannot drift. `MERGE_LEASE_PRIORITY_HEAD_PREFIXES=none` turns the head-prefix priority off in both. No new API calls.

What this means for consumer repos: nothing to configure; the change arrives with the next wrapper sync.
