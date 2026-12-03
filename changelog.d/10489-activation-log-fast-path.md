<!-- changelog: changed -->
- **Pull requests that change only activation logs now merge without an AI review or a final CI run.** Issue #10489.

  - A same-repository, non-draft PR into the default branch whose every changed file (and every rename source) is under `docs/deploy-activation/` gets `ai-review/head-gate` = `success`, `ci/final` = `success` (only in repos that use the `ci/final` status) and auto-merge straight from the review `gate` job. The reviewers, the security pass and the final CI run are skipped; `pr-body-lint` and any other required check still gate the merge. Forks, drafts, other bases, `force-review` / `e2e-smoke-test` / `ai:security-pass-failed` labels, a `[force-review]` title, known merge conflicts and any file outside the folder take the normal review.
  - In this repository, `CI quick` no longer runs for a push that changes only `docs/deploy-activation/**`, and the final-CI sweep no longer dispatches a run for a head whose `ci/final` is already `success` (`REVIEW_FINAL_CI ... outcome=exists reason=status_success`).
  - `/deploy-activate` now says that marking the session's log PR ready merges it once `pr-body-lint` passes, while a PR that also carries agents-file ID records takes the normal review.
  - Switch: `REVIEW_ACTIVATION_LOG_FAST_PATH_ENABLED` (default `true`). Set it to `false` to restore the normal review for log PRs.

What this means for consumer repos: after the next `@stable` sync, a log-only PR gets the head-gate success and auto-merge from the review gate; the consumer's own required checks still gate the merge. Set the repository variable to `false` to keep the normal review.
