<!-- changelog: changed -->
- **Nice-to-have and duplicate review findings on files the editor cannot change no longer open a follow-up issue.** Issue #11985 (AUD-005).

  - `scripts/review_issue_ledger.sh` records a non-security finding rated `nice-to-have`, or `duplicate-of:NNN` where `NNN` is another finding of the same round, as an `accepted-residual` author-side note instead of `unreachable` when its file is one the autofix editor may not change. It is listed under "Author-side notes" in the editor-summary comment, marked non-blocking.
  - Security findings, findings that name a failing check, `must-fix` findings, duplicates whose target is missing, and entries already `unreachable` keep the follow-up path.
  - The `REVIEW_UNREACHABLE` log line gains a `skipped_non_blocking=<n>` key after `nonactionable=` (before `skipped_already_filed=`, which stays last). Off switch: `REVIEW_UNREACHABLE_SKIP_NON_BLOCKING` (default `true`, job environment only).

What this means for consumer repos: nothing to do; fewer follow-up issues are opened for findings that never block a PR.
