<!-- changelog: fixed -->
- **Only the pipeline's own login can add post-Codex blockers to a failed implementation.** Refs #11338

  - The poller now reads the `## Post-Codex validation ...` comments and the `IMPLEMENT_FIXUP_BLOCKERS_V1` marker on a sub-issue or security-pass fix issue only when the pipeline's own login (the `GH_PAT` user, or a verified signed job-token comment) wrote them. Before, anyone who could comment on the issue could post that heading to add blockers to `depends_on`, hold the reissue back until `ai:needs-human`, or put issue references into the replacement issue body.
  - When the pipeline's login cannot be resolved and such a comment exists, the poller skips that issue for the tick and changes nothing.
  - New log line: `POST_CODEX_COMMENT_AUTHOR_FILTER`.
