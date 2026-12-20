<!-- changelog: changed -->
- **A clean forward merge from `stable` skips the AI review and merges after CI.** Refs #11258, Refs #11254 (issue #11599, plan `docs/plans/shorten-promote-cycle-plan.md` phase P4).

  - New `scripts/review_head_gate.sh forward-merge-clean` subcommand: an `auto/forward-merge-stable-*` PR from this repository into the default branch, opened by the pipeline login, is eligible only when its head has exactly two parents (parent 1 on the base tip, parent 2 on the `stable` tip) and `git merge-tree --write-tree <parent 1> <parent 2>` succeeds without conflict and yields the head's tree. The git checks run in a private commit-only partial fetch; no REST call is added.
  - The review gate (`scripts/review_autofix_step_evaluate_gate.sh`, `gate_forward_merge_fast_path`) routes an eligible PR to `deterministic-skip-merge` with `det_skip_reason=forward_merge_clean`. That job's existing forward-merge route enables a merge-commit auto-merge (never squash) after the required-checks and final-CI wait.
  - Merge conflicts, the single-issue security pass when the skip job cannot run it, `ai:security-pass-failed`, `force-review`, a trusted CI-failed marker on the head, extra changes and hand-resolved trees keep the full review. Every evaluation logs `REVIEW_FORWARD_MERGE_FAST_PATH outcome=…`. Switch: `REVIEW_FORWARD_MERGE_FAST_PATH_ENABLED` (default `true`; `false` restores today's full review).

What this means for consumer repos: nothing; forward-merge PRs from `stable` exist only in this repository.
