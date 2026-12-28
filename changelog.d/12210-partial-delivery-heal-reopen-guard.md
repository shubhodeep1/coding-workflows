<!-- changelog: fixed -->
- **The partial-delivery reopen guard never reopens a closed `ai:workflow-heal` issue.** Refs #12126. When a partial-delivery PR merges and its linked issue is already closed, `issue_pr_status.yml` now also passes the issue's cached labels to `scripts/partial_delivery.py reopen-decision --labels-json`. A heal issue stays closed and logs `PARTIAL_DELIVERY ... outcome=kept_closed reason=workflow_heal` (no warning), keeping the #8808 rule that automation never reopens a heal issue. Labels that cannot be read keep the issue closed too (`reason=labels_unavailable`, with the existing data-missing warning). No new API call.

What this means for consumer repos: nothing to do.
