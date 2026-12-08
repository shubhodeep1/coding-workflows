<!-- changelog: fixed -->
- **The duplicate-issue gate re-asks the model once when its final reply breaks the reply format, instead of letting the issue through.** Each rejected reply is now logged with its reason and a short excerpt.

On 2026-12-08 the workflow-failure heal intake filed #10922 and #10923, although #10910 already covered the same failed release-gate run. The gate had run, but the model's final reply failed the schema check (`reason=target_keys`, then `reason=verdict_keys`). The gate's fail-open rule then created both issues. `scripts/issue_dedup_gate.py` now spends one of the existing read rounds to ask again, with the rejection reason and the exact key sets. A second invalid reply still creates as before. A new `ISSUE_DEDUP_GATE op=invalid_reply round= reason= excerpt=` line shows what was rejected.

What this means for operators: fewer duplicate heal and check-triage issues when the model only slips on the format. No setting changes; the retry uses the `ISSUE_DEDUP_GATE_MAX_READ_ROUNDS` budget.
