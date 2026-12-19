<!-- changelog: fixed -->
- **Only the pipeline's own login can drive the validation fix loop from a tracking-issue comment.** Refs #11278

  - The poller now reads the "Runtime validation found fixable issues" comment only when the pipeline's own login (the `GH_PAT` user, or a verified signed job-token comment) wrote it. Before, anyone who could comment on the tracking issue could post that heading and move the project into `validation-fixing`, use up validation cycles, or fail the project.
  - When the pipeline's login cannot be resolved, the poller ignores every such comment for that tick and changes nothing.
  - New log line: `VALIDATION_FIX_COMMENT_AUTHOR_FILTER`.
