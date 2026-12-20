<!-- changelog: fixed -->
- **The `IMPLEMENT_FIXUP_BLOCKERS_V1` marker reader now checks the comment author itself (defence in depth).** Refs #11338

  - `sync_implementation_fixup_blockers` now reads the `IMPLEMENT_FIXUP_BLOCKERS_V1` marker on a sub-issue only when the pipeline's own login (the `GH_PAT` user, or a verified signed job-token comment) wrote it, even if it is handed unfiltered comments. Its one caller already passes comments the #11315 filter narrowed to that login, so this closes no open hole today; it keeps a future caller that passes unfiltered comments from letting a forged marker rewrite the issue's fix-up list.
  - The `## Post-Codex validation ...` comments on a sub-issue or security-pass fix issue are already read only from that login by the #11315 filter; that filter alone guards them, so a forged comment is logged once.
  - When the pipeline's login cannot be resolved, the marker is ignored and the fix-up state stays unchanged for that tick.
  - New log line shape: `POST_CODEX_COMMENT_AUTHOR_FILTER tracking_issue= reader=fixup_blockers issue= outcome=`. With today's caller no line of this shape is expected (an unavailable login shows only the #11315 `POST_CODEX_COMMENT_AUTHOR_FILTER issue= outcome=identity_unavailable` line); it appears only if a future caller passes unfiltered comments.
