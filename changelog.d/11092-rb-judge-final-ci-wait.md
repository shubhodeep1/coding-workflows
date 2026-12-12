<!-- changelog: fixed -->
- **A PR the review-blocked judge decided to merge now gets its final CI run and merges, instead of being re-judged until the review round cap labels it `ai:needs-human`.** Refs #10888, Refs #10901 (issue #11092).

  - `_pr_ensure_final_ci` no longer breaks when its caller passes a large runs listing. The listing was exported to every program the helper started, and once it passed Linux's 128 KiB environment-string limit every `jq` and `gh` call failed (`read_failed`, then `head_ref_unavailable`). Its log lines now say which read failed (`detail=`, `source=`, `bytes=`). A failed PR read is retried once, and then the judge's own same-repository head ref is used.
  - When the judge's checks wait times out with the required CI check not green, the judge marks the head `ai-review/judge-merge-pending` ("waiting for final CI"). Fork heads and refused dispatches are not marked, so the round cap still hands them to a person. The review sweep then dispatches final CI on that head instead of re-running the judge (`RB_JUDGE_MERGE_WAIT`, `AUTOFIX_SWEEP_SKIP ... detail=judge_final_ci_wait`), and re-runs the judge once final CI has finished.

What this means for consumer repos: nothing to configure. The sweep skip follows `VERDICT_WAIT_DISPATCH_SKIP_ENABLED` and the mark follows `MERGE_LEASE_REVOKE_ENABLED`, as before.
