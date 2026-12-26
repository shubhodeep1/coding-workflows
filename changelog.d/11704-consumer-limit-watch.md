<!-- changelog: added -->
- **The CI budget watch now warns before a consumer hits the review snapshot or AI Validate time limit.** Refs #11700, #11628 (issue #11704).

  - Once a day a schedule-only step of the `budget-watch` job runs `scripts/ci_budget_watch.py --consumer-limits`. It counts the default branch tree of this repository and of every `.github/ai/consumer_repos.json` entry with the real snapshot rules and limits of `scripts/review_untrusted_workspace.py`, and measures each consumer's latest 3 completed AI Validate runs that were not skipped (cancelled runs included) against the `validate` job's `timeout-minutes`; a run stopped at its time limit (reported as `cancelled` with the runner's timeout annotation) is always reported.
  - At 75% of a limit it opens one deduplicated `ai:ci-budget` issue per repository and limit, with the existing marker and cooldown. New setting `CI_BUDGET_REVIEW_SNAPSHOT_WARN_RATIO` (default `0.75`); validate time reuses `CI_BUDGET_JOB_WARN_RATIO`. New log prefix `CI_BUDGET_CONSUMER`.
  - A truncated tree is reported as a lower bound or as unknown, never as fine. An unreadable repository logs a warning and never fails the job.

What this means for consumer repos: nothing to do. Consumers are read with this repository's `GH_PAT` secret; without it only this repository is checked.
