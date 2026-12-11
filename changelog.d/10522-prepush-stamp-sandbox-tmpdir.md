<!-- changelog: fixed -->
- **The pre-push test gate now finds a stamp written inside the Claude Code Bash sandbox.** Sessions with the sandbox on no longer have to run the stamp a second time outside it before a push goes through.

`python3 .claude/hooks/prepush_affected_tests.py stamp` writes its stamp under `${TMPDIR:-/tmp}/claude-prepush-gate/`. Inside the macOS Bash sandbox `TMPDIR` is `/tmp/claude-<uid>`, but the `PreToolUse` hook that checks the stamp on a push runs outside the sandbox with the user temp dir, so it reported "No pre-push test stamp" after a stamp had passed. The hook now also looks under `CLAUDE_CODE_TMPDIR`, `CLAUDE_TMPDIR`, `/tmp/claude-<uid>` and `/tmp`. The stamp must still name the pushed commit, and a stamp in any of these locations, the hook's own `TMPDIR` included, must be a regular file owned by the current user. When several locations hold a stamp for the same commit, the newest one counts.

What this means for interactive sessions: commit, run `stamp` once (sandboxed or not), and push. Consumer repos get the fixed hook on the next `@stable` sync.
