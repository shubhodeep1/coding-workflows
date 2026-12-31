<!-- changelog: fixed -->
- **A clean single-issue security audit no longer silently drops findings in code it did not change.** Before it closes a branch's security follow-ups, the report step now checks whether each cited file changed since the audit that raised the finding.

Model audits are not deterministic, so a later clean audit could close a real finding whose code never changed (for example #11543 and #11570). Now, for each open follow-up of the audited branch:

- If the cited file changed, the follow-up and its PR are closed as before.
- If the cited file is unchanged and is the same as on the default branch, the follow-up and its PR are still closed, and the finding is re-filed as a new `ai:security` issue against the default branch. The new issue has no `Integration branch:` or `Pull request:` line, so it never holds the audited PR. A finding that already has an open default-branch issue (one with no `Integration branch:` line) is not filed twice.
- If the cited file is unchanged but the PR added or edited it, the follow-up is closed as before.
- If the cited file is unchanged in the PR but the default branch changed it after the PR branched, nothing is re-filed and the follow-up and its PR stay open (`reason=default_branch_changed`).
- If the check cannot be made (no `Audited head:` line, an unreadable location, a missing commit, merge base or default-branch ref), the follow-up and its PR stay open, and the audited PR is not held by them.

What this means for operators: follow-ups filed before consolidated bodies (per-finding issues without an `Audited head:` line) now stay open after a clean audit instead of being closed, and the log shows `SINGLE_ISSUE_SECURITY_PASS ... outcome=followup_kept`, `followup_refiled` or `followup_refile_failed` for each item.
