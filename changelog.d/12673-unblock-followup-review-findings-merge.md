<!-- changelog: fixed -->
- **The unblock judge no longer files a second follow-up for a pull request that already has an open review-findings follow-up.** When the judge accepts a pull request with a follow-up, it now adds its instructions as a comment on the PR's open "Review findings the autofix editor cannot reach - PR #<n>" issue instead of opening a new `Follow-up to #<n>` issue.

The check reuses the open-issue listing the judge already reads for its own follow-ups, so it makes no extra API call. An existing unblock follow-up of the same item still takes precedence, a findings issue that must be fixed on the PR's own branch (`route=pr_branch`) is not reused, a follow-up routed to a project integration branch still gets its own issue, and issue items are unchanged. If the listing fails, the follow-up is created as before. The judge logs `UNBLOCK_JUDGE ... op=create_issue outcome=followup_merged_into_existing existing=<m>` when it merges.

What this means for operators: one PR no longer produces two follow-up issues for the same work, each with its own clarify, plan and dependency wait.
