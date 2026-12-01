<!-- changelog: fixed -->
- **A pull request whose recorded head is behind its branch no longer burns a full round cap of reviews.** Refs #10123, #10120 (issue #10385).

  - After a review run pushes, the push step now checks that the pull request's head moved to the pushed commit (up to 3 reads over about 20 s) and logs `AUTOFIX_PUSH_PR_HEAD ... outcome=synced|desync|superseded|read_failed`; a `desync` also raises a warning in the run.
  - Before the review sweep parks a PR at the round cap, it compares the PR's recorded head with its branch tip (one branch read, plus up to 2 live pull request reads about 10 s apart when they differ; same-repo PRs only). If the pull request's head moved during the sweep but is still not the branch tip, the PR is skipped for that sweep with no label or comment and checked again on the next one. When they still differ, it tries one "update branch" with the real branch tip; if GitHub moves the head, the new head is reviewed as usual. Otherwise the PR gets one comment naming both commits, the `ai:needs-human` label and one alert, instead of the round-cap message, and no further review is dispatched for the stale head. A failed read keeps today's round-cap behaviour.
  - Switches: `PR_HEAD_DESYNC_GUARD_ENABLED` (default `true`) and `PR_HEAD_DESYNC_RESYNC_ENABLED` (default `true`). Set either to `false` to turn that part off.

What this means for consumer repos: after the next `@stable` sync, review runs log whether GitHub picked up each autofix push. The sweep change applies where the review sweep runs.
