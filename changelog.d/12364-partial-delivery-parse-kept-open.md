<!-- changelog: fixed -->
- **A merged PR that carries the partial-delivery marker but has a deferred-scope section that cannot be read no longer closes its issue.** Refs #12364 (follow-up to #11779 / #12144).

  - In `issue_pr_status.yml`, `handle_partial_delivery_merge` used to close the issue with `ai:merged` when the exact marker line matched and every binding check passed but `scripts/partial_delivery.py pr-body-status` did not return `partial` (for example a missing heading or an empty bullet list). That lost the deferred items without anyone noticing.
  - Such an issue now stays open in `ai:clarification`, gets a `::warning::` asking for `/reclarify`, is left out of lineage finalization, and logs `PARTIAL_DELIVERY ... outcome=kept_open reason=parse_<helper reason>` (`parse_unknown` when the helper reason is missing or not a plain `[a-z_]` token). `outcome=skip reason=not_partial` is no longer logged.
  - An issue that is already closed goes through the same reopen guard as a readable partial PR: if the pipeline closed it within 600 seconds of the merge it is reopened (`outcome=reopened reason=parse_<helper reason>`) and kept open as above. Any other closed issue gets no label change and logs `outcome=kept_closed reason=parse_<helper reason> guard=<reason>` with a `::warning::` asking to reopen it and post `/reclarify`; a closed `ai:workflow-heal` issue stays closed without that warning.
  - The `foreign_head`, `unbound_issue` and `author_mismatch` binding exits still close the issue as before. The only added GitHub API call is the `gh issue reopen` on the reopen path.

What this means for consumer repos: nothing to do; `PARTIAL_DELIVERY_TRACKING_ENABLED=false` still turns the whole partial-delivery handling off.
