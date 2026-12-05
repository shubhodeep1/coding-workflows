<!-- changelog: fixed -->
- **A merge into `stable` waits while a release gate for `stable` runs, and Auto release stable no longer starts a gate that a ready pull request is about to invalidate** (Refs #10303).

On 2026-11-29 the stable release gate passed every test job and then refused to publish (`RELEASE_STALE_TIP`), because a pull request merged into `stable` 93 minutes into the 2h58m gate. Now:

- The pipeline defers a merge into `stable` while a release-mode `test-and-mark-stable.yml` run for `stable` is queued or running (`RELEASE_GATE_MERGE_HOLD outcome=deferred`). `gate_only`, `dry_run` and promote-cycle gates do not hold merges, and pull requests into `main` are not affected. A gate older than `RELEASE_GATE_MERGE_HOLD_MAX_MINUTES` (default `300`, `0` turns it off) no longer holds.
- `Auto release stable` skips a tick with `AUTO_RELEASE_SKIPPED reason=ready_pr_pending` while an open pull request into `stable` has a green `ai-review/head-gate`, carries `ai:ready-to-merge` (on the pull request or its linked issue) or has auto-merge armed, for at most `AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS` (default `6`) per pull request.
- A gate that ends with `RELEASE_STALE_TIP` dispatches the `Auto release stable` check once, so the new tip does not wait up to six hours; that check keeps every other guard.

What this means for consumer repos: nothing changes in consumer workflows.
