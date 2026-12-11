<!-- changelog: fixed -->
- **A `files_touched:` block quoted in a fenced code example no longer sets an issue's scope.** Refs #10679 (finding AUD-004; issue #10689).

  - `extract_files_touched` in `scripts/files_touched_scope_guard.py` and its verbatim copy in `scripts/review_reject_verify.sh` skip `files_touched:` keys inside fenced code blocks (three or more backticks or tildes, closed by a later line of only the same character that is at least as long). An opening fence with no closer is treated as plain text.
  - When the body has an unfenced `<!-- ai:pipeline-plan-grant:v1 -->` marker, the first unfenced block after it wins; with none after it, the first unfenced block anywhere is used, as before. A malformed block after the marker still yields no allowlist.
  - `files_touched_block_state` counts only unfenced keys as a malformed block, so a body that only quotes an example reads `missing` and the pipeline writes its own plan grant (the #10064 incident).

What this means for consumer repos: after the next `@stable` sync, issues that quote another issue's grant in a code block get their own plan grant instead of being held as `ai:scope-blocked`.
