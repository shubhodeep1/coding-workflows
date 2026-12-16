<!-- changelog: fixed -->
- **Only the pipeline's own login can name blockers for an implementation-failed re-issue.** Refs #11315

  - The poller now reads a sub-issue's "Post-Codex validation" comments only when the pipeline's own login wrote them. The same rule applies to a security-pass fix issue that failed implementation. Before, anyone who could comment on the sub-issue could post that heading with `- #N` lines, park the re-issue behind issues that never close, escalate it to `ai:needs-human`, and spend one API read per listed number on every tick.
  - One comment now adds at most 10 blockers, and when it carries an `IMPLEMENT_FIXUP_BLOCKERS_V1` block, only the numbers that block lists. The fix-up metadata (`fixup_issue_numbers`, `blocks_source_issue`) is also read only from the pipeline's own comments.
  - When the pipeline's login cannot be resolved, the re-issue waits for a later tick.
  - New log line: `POST_CODEX_COMMENT_AUTHOR_FILTER`.
