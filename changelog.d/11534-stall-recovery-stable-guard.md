<!-- changelog: security -->
- **Stall recovery no longer pushes an empty commit straight onto `stable`.** Refs #11534

  - The managed and standalone retrigger_review empty-commit fallbacks in the poller now check the PR head with `stable_direct_push_guard stall_recovery` (with an inline fallback when the helper is not loaded) before fetching, committing or pushing. A `stable` head is refused: the poller logs `STABLE_DIRECT_PUSH_REFUSED source=stall_recovery ref=refs/heads/stable` and `STALL_REVIEW_RETRIGGER_SKIP ... reason=fallback_push_failed detail=stable_refused`, skips the push and continues with the next item without spending recovery budget.
  - The review-blocked judge's `stable` fix-PR route now prunes stale worktree records after removing its temporary worktree.

What this means for consumer repos: nothing to configure.
