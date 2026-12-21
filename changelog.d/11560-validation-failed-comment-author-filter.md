<!-- changelog: fixed -->
- **Only the pipeline's own login can supply the validation-failure reason from a tracking-issue comment.** Refs #11560

  - When a tracking issue carries `ai:validation-failed` or `ai:validate-failed`, the poller now takes the failure details only from a "Runtime validation" / "Validate workflow failure" comment written by the pipeline's own login (the `GH_PAT` user, or a verified signed job-token comment). Before, anyone who could comment on the tracking issue could post a newer comment with that heading and choose the failure class (`deterministic_*`, `harness_error`) and the stored `validation_failure_reason`.
  - When the pipeline's login cannot be resolved, or no trusted comment matches, the poller uses the generic "Validation workflow reported failure" reason.
  - New log line: `VALIDATION_FAIL_COMMENT_AUTHOR_FILTER`.
