<!-- agents: section="Workflow architecture" -->
- **Partial-delivery reopen guard skips heal issues (issue #12210, Refs #12126).** In `.github/workflows/issue_pr_status.yml`, `handle_partial_delivery_merge` reads the closed issue's labels from the step-local `ISSUE_TRIAGE_META_JSON` cache (no new API call) and passes them as `--labels-json` to `scripts/partial_delivery.py reopen-decision` (`reopen_decision(labels_json=...)`). The label check runs before the closer and window checks:
  - A label equal to `ai:workflow-heal` (trimmed, case-insensitive) gives `decision=keep_closed reason=workflow_heal`. The issue is left unchanged and only the `PARTIAL_DELIVERY` line is logged; there is no `::warning::`, because that warning tells the operator to reopen.
  - Labels that were passed but are not a JSON list of strings (including a missing cache entry, `null`) give `keep_closed reason=labels_unavailable` with the existing data-missing `::warning::`.
  - Leaving `--labels-json` out skips the check (old behaviour for other callers).
  - This corrects the #8808 note that partial-delivery tracking needs no guard: since #12100 it can reopen issues, and this check keeps closed heal issues closed. An `OPEN` heal issue keeps the existing kept-open flow.

<!-- agents: section="Stable log prefixes (contractual)" -->
- Issue #12210 adds two reason tokens to the existing `PARTIAL_DELIVERY` prefix (`issue_pr_status.yml`, `mode=merge`): `outcome=kept_closed reason=workflow_heal|labels_unavailable`.
