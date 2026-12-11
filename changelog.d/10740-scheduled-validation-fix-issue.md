<!-- changelog: added -->
- **A scheduled validation that keeps failing now hands the failure to the pipeline.** Refs #7553 (issue #10740).

  - `scripts/validate_scheduled_sink.sh` counts consecutive failing scheduled runs on line 2 of the `ai:scheduled-validation-failed` issue (`<!-- ai:scheduled-validation-failures:v1 count=<k> -->`; an older issue without the line counts as one failure). Once the count reaches `SCHEDULED_VALIDATION_FIX_AFTER_FAILURES` (default `2`), it opens one fix issue labelled `ai:engine-claude` whose first line is `<!-- ai:scheduled-validation-fix:v1 sink=<n> -->`. The fix issue links the sink issue with `Refs #<n>` and gives the failing tests, failure summary, commit, run URL and the app container's last 200 log lines, redacted with `workflow_failure_heal.py redact-stream` (no log is posted when redaction is unavailable). Only one fix issue per sink issue is open at a time.
  - When a later scheduled run passes and closes the sink issue, the fix issue gets one comment and stays open.
  - `scripts/validate_driver.sh` adds an optional `app_log_tail` field (last 200 lines of the app service log) to a failing result.
  - Switch: `SCHEDULED_VALIDATION_FIX_ISSUE_ENABLED` (default `true`). Log prefix: `SCHEDULED_VALIDATION_FIX_ISSUE`.

What this means for consumer repos: after the next `@stable` sync, a repository that opted in to scheduled validation (`AI_VALIDATE_SCHEDULE_ENABLED=true`) gets an `ai:engine-claude` fix issue after two failing weekly runs in a row, so the pipeline works on the red default branch without a person reading the sink issue. Set `SCHEDULED_VALIDATION_FIX_ISSUE_ENABLED` to `false` to keep only the sink issue.
