<!-- changelog: fixed -->
- **A head whose security audit came back clean now merges without the reviewer panel running on it a second time.**

After a review that makes no edits, the single-issue security pass audits the head. A clean audit dispatches the review again "to merge this head". The review gate treated that newer clean result as a reason to review the head again, so the reviewer panel and the editor ran over the same head a second time. When that second panel found one more wording point, the editor pushed it, the head moved, and the review and the audit both started over. PR #10514 (tests only) got a renamed test and a new head this way at 03:25-03:44 on 2026-12-02. PR #10462 (one `timeout-minutes` line) went through reviewer panels on four heads between 11:16 and 01:25 with no change to its code.

The gate now sends such a head to the existing `deterministic-skip-merge` job and logs `AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=skip reason=security_pass_clean_same_head` (`deterministic_skip=true`, `det_skip_reason=security_pass_clean_same_head`, `det_skip_security_pass=true`). It does this only when the head's clean review marker matches the current head, base and review-support SHA, the newest security-pass marker for the head is `status=clean`, and both markers come from the pipeline account. That job runs the security pass in gate mode, which finds the clean marker and returns `hold=false` without starting another audit. It then posts the `ai-review/head-gate` success and runs the base-freshness check, the merge lease, the required-checks wait and the squash auto-merge. A `findings` or `failed` result, an untrusted or other-head marker, a newer failure comment, a final-CI hand-back or repair request, a freshness CI failure, or a newer human comment or review still sends the head to a full review, as before. The full review also runs, with `route_block=<token>` in the log line, when the skip job could not run the pass or merge the head: `force-review`, a no-PR claude-branch review, a merge conflict, an `ai-sync/stable` head, a PR not eligible for the pass, `AUTOFIX_SKIP_RUNS_SECURITY_PASS` not `true`, or `ai:security-pass-failed`.

| The numbers that matter | Value |
| --- | --- |
| `codex-agent` jobs saved | 1 per clean audit |
| Extra API calls in the gate | 0 |
| New jobs or workflows | none |
| New repo variable | `REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED` (default `true`) |

What this means for operators: a PR with a clean audit merges on the run the audit dispatches, and gets the `ai:review-skipped` label the skip path applies (as `freshness_sync` and `final_ci_now_green` heads do). To go back to re-reviewing after a clean audit, set `REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED=false`; any value other than `true` or `false` does the same with a warning.
