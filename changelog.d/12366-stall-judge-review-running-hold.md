<!-- changelog: fixed -->
- **The stall judge no longer hands a PR to a person while a review of its current head is running.** `invoke_stall_judge` in `scripts/orchestrate_poll_process.sh` already held `escalate_human` and `close_and_reissue` while a review run of the linked PR's head was queued for a runner. A review that had already started did not hold anything, so on issue #11892 the judge escalated twice while review run 52060482747 was in progress and `ai:needs-human` was applied. A review run of the current head (exact `headSha` match) that is `in_progress` and started less than `REVIEW_RUN_MAX_RUNTIME_MINUTES` ago (default 250) now holds the same two actions, in the same three places: the judge-failure and unparseable-output fallbacks, the escalate streak, and the hold after the judge answers. The judge comment still posts, labelled `(held: review_running_for_head)`; nothing is dispatched and no attempt is counted. The diagnostics gain `review_running_for_head`, and the stall-judge prompt tells the judge not to escalate or re-issue while it is `true`.

| The numbers that matter | Value |
| --- | --- |
| Extra API calls | 0 (same branch listing) |
| Longest hold | `REVIEW_RUN_MAX_RUNTIME_MINUTES` from the run's start |

What this means for operators: watch for `STALL_RECOVERY ... reason=review_running_for_head` in poller logs; `STALL_JUDGE_LIVE_REVIEW_RUNS_ENABLED=false` turns this hold off together with the queued-review hold.
