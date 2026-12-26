<!-- changelog: fixed -->
- **A review follow-up routed to a pull request's branch no longer stays open for good after that pull request ends.** Refs #11586, #11608, #11514.

  - The poller's orphan sweep (`scripts/orphan_fixup_close.py` `sweep-select`, run by `close_orphan_fixup_chains_sweep` in `scripts/orchestrate_poll_process.sh`) now handles findings follow-ups that carry the `AI_REVIEW_UNREACHABLE_ROUTE ... route=pr_branch` marker once their pull request is no longer open.
  - Pull request merged: the sweep removes the pipeline's own routing sentence, `Target branch` line and route marker, so the follow-up targets the default branch, and posts `/reclarify` once. It first re-reads the issue and leaves it alone if the body changed since the sweep listed it. Clarify then plans it against the default branch or closes it as already satisfied.
  - Pull request closed without merging: the follow-up is closed as not planned with a comment naming the pull request. When a trusted comment (the pipeline, or an owner, member or collaborator) has a line `Replacement pull request: #<n>`, the sweep waits for that pull request: if it merges, the follow-up is handled like a merge; if it is closed without merging, the follow-up is closed naming both.
  - Each follow-up is handled at most once (a marker comment from the pipeline login). A follow-up with more than 100 comments whose pull request was closed is left alone, since an older replacement line could be hidden. A `Target branch` or `Integration branch` line a person wrote is never changed, and the sweep leaves that follow-up's body alone.
  - Extra cost: at most 2 aliased GraphQL queries per tick, and only while such a follow-up's pull request has ended. No new variable: `ISSUE_ORPHAN_SWEEP_ENABLED`, `ORPHAN_FIXUP_CLOSE_DRY_RUN` and `ISSUE_ORPHAN_SWEEP_MAX_ACTIONS` cover it.

What this means for consumer repos: nothing to do.
