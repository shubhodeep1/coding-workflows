<!-- changelog: fixed -->
- **Review-blocked judge merges no longer stall at the .claude live-copy hold.** The merge probes now ignore the `GIT_DIR` and `GIT_WORK_TREE` that the review job exports.

`git init --bare` refuses `GIT_WORK_TREE`, so in the `AI Review & Autofix` review job the live-copy premerge hold failed with `reason=probe_init_failed`. The judge decided `merge`, the PR took the main merge lease, then released it as `claude_live_copy_unknown` without merging, about every 10 minutes. The live-copy hold, the shared merge-tree probe and the merge-train probe now create their private bare repositories with the git repository variables removed.

| The numbers that matter | Value |
| --- | --- |
| PRs waiting on `ai:merge-lease-wait` in coding-workflows when found | 41 |
| Lease take/release cycles of PR #10962 between 21:25Z and 22:38Z on 2026-12-11 | 6 |

What this means for operators: judge-approved PRs merge through the lease again, and the queue behind them drains without hand merges.
