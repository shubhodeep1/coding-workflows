<!-- changelog: fixed -->
- **A review edit can no longer leave a `.claude/` template and its live copy different.** Refs #10386, #10252.

  - The review editor may change `workflow-templates/.claude/<file>` but not the live `.claude/<file>`. Before the review commit, a template edit is now put back to the reviewed head when the two copies were identical there, the pull request changed the live copy, and the edit would leave them different. The editor's other edits are still committed.
  - The editor summary comment lists the withheld files and carries the existing `review_editor_sandbox_path_excluded` marker, so the fix-up is ordered in the same round instead of after a red final CI.
  - While a template edit is withheld, the review run does not run the security pass, enable auto-merge, mark linked issues ready to merge or send the success notification. A withheld edit that cannot be put back fails the commit step instead of being pushed.
  - A template with no live copy, a pair that already differed, or a live copy the pull request did not change is committed as before.
  - Switch: `REVIEW_CLAUDE_TWIN_PARITY_GUARD_ENABLED` (default `true`). Set it to `false` to commit those edits as before.

What this means for consumer repos: nothing changes unless the repository keeps both `.claude/` and `workflow-templates/.claude/` copies of the same file; the guard then applies after the next `@stable` sync.
