<!-- changelog: fixed -->
- **Managed poller paths act only on the issue's own implementation PR, and label repair keeps `ai:done` while that PR is open.** Refs #11339 (issue #11762, incident tele-funtoken-msg-scoring#6931).

  - The review-blocked loop, the ready-to-merge merge loop, the conflict update-branch/dispatch loop, the wave judge's PR-diff context and the judge revert path in `scripts/orchestrate_poll_process.sh` now pick their PR with `_resolve_issue_implementation_pr` (open `ai/issue-<n>` branch first, then cross-references that pass `_pr_json_is_issue_implementation_pr`) instead of the last PR that merely mentions the issue. A `Refs #N` PR is no longer reviewed, merged, updated or reverted on the item's behalf.
  - When the PR lookup is inconclusive (`pr_fetch_failed`), the review-blocked, merge and conflict loops skip the item for the tick without touching labels; a failed fetch no longer reads as "closed, not merged" and adds `ai:closed`.
  - The review-blocked external-commit reset swaps `ai:review-blocked` for `ai:done` in one edit, so the item always keeps a phase label.
  - `reconcile_managed_issue_labels`: with no phase label, an open issue and an open, unmerged verified implementation PR, the repair adds `ai:done` instead of the `ai:clarification` fallback. Without an open PR the fallback is unchanged, and a merged PR still gives `ai:merged`.
  - The revert path reverts only a merged verified implementation PR and otherwise logs `::warning::Revert skipped for issue #N: no merged implementation PR resolved (reason=...)`.

What this means for consumer repos: nothing to do; there is no new setting or log prefix.
