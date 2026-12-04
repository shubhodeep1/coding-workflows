<!-- changelog: changed -->
- **Opening an issue in the session's own repository is now a routine `gh api` write.** `.claude/hooks/gh_api_write_guard.py` (and its `workflow-templates/` twin) no longer prompts for `POST repos/<this repo>/issues` when the call sets only `title`, `body` and `labels`.

The built-in GitHub MCP server is retired, so sessions now open issues with `gh api`. Until now that always raised a permission prompt, even in Auto mode, which stalled unattended scheduled tasks that file issues on the user's standing approval (for example a consumer repo's daily flash-offer pickup). CLAUDE.md §23.B now lists opening an issue in this repository, when the user asked for it or a standing approval covers it, as a routine write. Any other field (assignees, milestone), another repository, a method other than POST, `--input` or a file-backed `-F body=@file` still prompts, exactly as before.

| The numbers that matter | Value |
| --- | --- |
| Endpoint | `POST repos/<owner>/<repo>/issues` (local checkout's repository only) |
| Allowed fields | `title`, `body`, `labels` |
| New tests | 2 allowed, 5 still prompting |

What this means for consumer repos: once this release syncs, sessions open issues without a prompt, within the same §31 and standing-approval rules that already decide when an issue may be opened.
