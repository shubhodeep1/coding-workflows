<!-- changelog: fixed -->
- **A conflict resolver that makes no progress no longer re-runs the review on the same head.** Refs #11118, #11089, #11100 (issue #11897).

  - When two resolver attempts leave the same conflicted files unchanged (exit class `no_progress`) on a head that is not an integration sync, `scripts/review_conflict_resolve.sh` now records `AUTOFIX_FAILURE_REASON=conflict_resolver_no_progress`. The reason is non-retryable, so the identical-failure cap stops the head on the first failure marker, the heal intake posts the PR diagnosis instead of opening a heal issue, and the unblock judge refuses `retry_budget` on the capped head.
  - The last 20 lines of the resolver summary are logged as `RESOLVER_NO_PROGRESS_SUMMARY` lines, printable ASCII only, so the summary cannot start a workflow command.
  - Integration-sync heads keep their current route to the orchestrator integration judge.

What this means for consumer repos: nothing to do; a PR whose conflict the resolver cannot move is parked with `ai:needs-human` after one run instead of being re-reviewed. Merge the conflict by hand and push.
