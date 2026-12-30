<!-- changelog: fixed -->
- **A pull request whose quick final CI run fails on its own test goes straight back to review again.** Since 20 December 2026 every such run was followed by a full CI run instead.

The step that decides this (`final-ci-failed` in `.github/workflows/ci.yml`) reads the failed job's log. The `gh` on the runners refuses a log with colour codes unless the call passes `--allow-escape-sequences`, and `scripts/ci_cancelled_rerun.py` did not, so the step logged `REVIEW_FINAL_CI_DELTA_OWN ... reason=log_unreadable` and started the full suite. The daily issue and pull request audit (`scripts/issue_pr_audit.py`) read job logs the same way and is fixed too.

| The numbers that matter | Value |
| --- | --- |
| Failed quick runs on 28 December 2026 with `log_unreadable` | 19 of 22 |
| Length of the quick runs checked that day | about 55 to 75 minutes |

What this means for operators: a failing test shows up in review after the quick run, not after a second full run that may stop on a newer `ci.yml`.
