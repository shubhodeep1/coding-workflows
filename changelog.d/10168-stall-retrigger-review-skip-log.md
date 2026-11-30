<!-- changelog: changed -->
- **Stall recovery now logs why it did not re-trigger a review.** Refs #10168 (follow-up to #10080, Refs #9394).

  - Every stall-recovery `retrigger_review` pass that dispatches no review prints one `STALL_REVIEW_RETRIGGER_SKIP issue=<n> pr=<n|none> path=executor|standalone reason=<token> detail=<token|none> phase=<phase>` line. It covers the managed executor arm, the standalone arm and the standalone guards that stop the action first. Reasons include `inflight`, `merge_train`, `capacity_wait`, `pr_ai_hold`, `merge_conflict`, `dispatch_already_active`, `listing_incomplete`, `default_branch_unavailable`, `head_advanced`, `fallback_push_failed`, `missing_head`, `wrong_pr`, `pr_lookup_failed` and `no_implementation_pr`.
  - Logging only: the existing `STALL_SKIP` lines, recovery budget and dispatch decisions are unchanged, and no API calls are added.
  - Alert break-glass: the `scripts/alert_self_fix_break_glass.sh` header now lists its `ALERT_BREAK_GLASS candidate` line, and new tests lock `ALERT_TRIAGE_BREAK_GLASS_ENABLED` to off when it is unset or set to anything but `true`. The script's behaviour is unchanged.
