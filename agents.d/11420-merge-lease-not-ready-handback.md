<!-- agents: section="Workflow architecture" -->
- **Merge-lease not-ready hand-back (issue #11420; Refs #11342, #11057, #10098).** In both grant loops of the merge-lease tick (`_mt_merge_lease_tick`, `_mt_merge_lease_tick_multi` in `scripts/review_merge_train.sh`), a waiter that `_merge_lease_pr_ready` finds not ready is classified by `_merge_lease_not_ready_class` (`scripts/pr_checks_lib.sh`). The classifier makes no API call and uses only the listing labels, `MERGE_LEASE_NOT_READY_REASON` and `MERGE_LEASE_FINAL_CI_STATE`.
  - Classes, in order: `acceptance_unmet` (the `ai:acceptance-unmet` label, matched case-insensitively), `conflict` (`not_mergeable`), `final_ci_failed` (`ci/final` failure or error), and `final_ci_missing` (`ci/final` absent on a same-repo head).
  - `_mt_merge_lease_not_ready_handback` removes `ai:merge-lease-wait` (one label DELETE) and logs the route: `review`, `conflict_resolve`, `final_ci_repair` or `final_ci_sweep`. The tick dispatches nothing itself. The review sweep and `scripts/review_final_ci_sweep.sh` pick the unlabelled PR up, and the lease gate labels it again once it reaches the merge path.
  - These waiters keep their label, as before:
    - one with a pending `ci/final`;
    - a fork head;
    - a green un-park waiter;
    - the one `final_ci_missing` waiter this tick dispatched final CI for;
    - every absent waiter while a release gate holds the dispatch.
  - A handed-back waiter is never the ready fallback. It is left out of `MERGE_LEASE_QUEUE` and `MERGE_LEASE_QUEUE_STARVED`, and it gets no skip entry.
  - Grant rules are unchanged. The rotation probe stays dispatch-only. Head-gate-less waiters keep the existing ineligible-path unlabel.
  - Switch: `MERGE_LEASE_QUEUE_READY_ONLY_ENABLED` defaults to `true` in the library. Only a case-insensitive `false` turns it off. It is not wired into any workflow `env:` yet, so the rollback is a revert.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `MERGE_LEASE` (issue #11420) has a new outcome: `MERGE_LEASE pr=<n> base=<b> mode=tick outcome=handed_back reason=<acceptance_unmet|conflict|final_ci_failed|final_ci_missing> route=<review|conflict_resolve|final_ci_repair|final_ci_sweep>`. `MERGE_LEASE_QUEUE` (issue #11420) has a new optional trailing field, ` not_ready=<n>`: the number of waiters handed back on that base this tick. It is printed only when n > 0, and an absent field reads as 0. No new prefix.
