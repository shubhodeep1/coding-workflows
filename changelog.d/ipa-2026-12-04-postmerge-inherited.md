<!-- changelog: changed -->
- **The check after merge no longer reopens an issue for a failure the base branch already had.** Refs #10679 (finding AUD-003; issue #10681).

  - When a failing post-merge run would reopen the issue (`recurred`), `scripts/persist_postmerge_verify.py` now reads the newest completed run of the same workflow on the merge commit's first parent. If the same job (exact name or matrix prefix; with no named job, every failed job) also failed there, the outcome is the new `inherited`: the `ai:verify-pending` label is removed, an unverified-style comment names the inherited job, the issue is not reopened and no re-plan is counted toward `PERSIST_MAX_APPROACHES`.
  - When the parent run or its jobs cannot be read, or the job passed on the parent, the result stays `recurred` as before.
  - Switch: `POSTMERGE_VERIFY_INHERITED_CHECK` (default `true`), read from the environment of the job that runs the script. Set it to `false` there to keep the earlier behaviour exactly. No workflow forwards it from a repository variable yet, so a repository variable alone has no effect.
  - Jobs lists cut off at 100 (`total_count` larger than the jobs returned) also keep `recurred`.

What this means for consumer repos: after the next `@stable` sync, issues merged while the default branch was already red on the same job are no longer reopened by the check after merge.
