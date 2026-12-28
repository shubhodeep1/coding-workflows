<!-- changelog: changed -->
- **The four merge-conflict hand-over switches from #11754 can now be set as repository variables.** Before, the workflows did not pass them to the scripts, so turning one off needed a code change.

`RESOLVER_HANDED_OVER_HEAD_SKIP_ENABLED` and `RB_JUDGE_MERGE_CONFLICT_HANDOVER_ENABLED` are now forwarded by `review_autofix.yml` (resolver step and review-blocked judge step), and `UNBLOCK_BASE_DELIVERED_ENABLED` and `UNBLOCK_BASE_DELIVERED_FETCH_DEPTH` by `unblock_judge.yml`. The workflow defaults (`true`, `true`, `true`, `300`) match the script defaults, so nothing changes until a variable is set. Refs #11754, Refs #12154.

What this means for operators: nothing to do.
