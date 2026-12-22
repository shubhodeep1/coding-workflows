<!-- changelog: changed -->
- **Slow full validations get a deadline derived from the job limit, and every run records its phase and repo-check durations.** Refs #11536

  - The `validate` job limit is now 270 minutes. The `Run validation process` deadline defaults to, and is capped at, the job limit less a fixed 35-minute reserve (235 minutes); the backstop is 245. A test fails when the deadline plus the reserve, or the backstop, is above the job limit.
  - `validate_process.sh` writes each phase's and each repo check's duration to `validation_durations.json`, the `durations` object in `validation_status.json` and the run summary, and warns once when a run has used 80% of its deadline.
  - `scripts/run_validation_repo_checks.sh` prints a `# repo-check duration:` line after each check.

What this means for consumer repos: the change arrives with the next `@stable` release. Unset `VALIDATION_STEP_DEADLINE_MINUTES` now means 235 minutes (it was 150), and values up to 235 are accepted (the cap was 155). A repository that set the variable keeps its value. Hung runs still stop before the job limit and name their phase.
