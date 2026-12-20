<!-- changelog: fixed -->
- **Only the pipeline's own login can supply the validation failure reason from a tracking-issue comment.** Refs #11570

  - When a tracking issue carries `ai:validation-failed` or `ai:validate-failed`, the poller now reads the "Runtime validation ..." or "Validate workflow failure" comment only when the pipeline's own login (the `GH_PAT` user, or a verified signed job-token comment) wrote it. Before, anyone who could comment on the tracking issue could post that heading and add a deterministic-failure marker that skipped the recovery budget, add `harness_error` text that held the project as harness-broken, or put their own text into the failure reason that the project judge reads.
  - When the pipeline's login cannot be resolved, or only other authors posted such a comment, the project is still marked failed, with the generic "Validation workflow reported failure" reason.
  - New line shape under the existing `POST_CODEX_COMMENT_AUTHOR_FILTER` log prefix: `reader=validation_failure`.
