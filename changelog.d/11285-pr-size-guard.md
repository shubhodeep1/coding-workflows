<!-- changelog: added -->
- **A new PR size guard hook ships that stops interactive sessions from opening a pull request larger than a CLAUDE.md §31.A small fix unless the owner approves it.** Refs #11285. The `PreToolUse` hook, `.claude/hooks/pr_size_guard.py`, wired in both `.claude/settings.json` copies, measures the diff of every pull request a Claude Code session opens and stops the over-limit ones.

The hook runs on `gh pr create`, `gh api repos/<owner>/<repo>/pulls` POSTs, `gh api graphql` `createPullRequest` mutations and any MCP `create_pull_request` tool. It diffs the head against the base with local git only, so it makes no GitHub API call. Pushing to an existing pull request is not checked. A change is over the limit when it touches more than 2 counted files, any workflow, any `db/contracts/` file, or adds an env var the base tree does not have. In Manual, Accept-edits, Plan and Auto mode the call goes to the permission prompt, where only the person at the keyboard can allow that one PR; in bypass and `dontAsk` mode it is denied. Text the session writes, such as a PR-body line, a commit message, an env var or a branch name, never unlocks it.

| The numbers that matter | Value |
| --- | --- |
| Counted files allowed | 2 (`PR_SIZE_GUARD_MAX_FILES` can lower it to 0 or 1, never raise it) |
| Not counted | `tests/**`, `test_*.py`, `*.test.*`, `changelog.d/*.md`, `agents.d/*.md` |
| Settings matchers | `Bash`, `mcp__.*__create_pull_request` (in both settings copies; see For contributors) |
| Exempt | `claude/write-plan-*` heads whose diff only touches `docs/plans/` and fragments |
| Git timeout per command | 5 seconds; a git failure lets the call through with a warning, unless the file, workflow or contract rules already put the PR over the limit |
| Unmeasurable (prompt or deny) | another repo, a fork head, an unresolved head or base, an unreadable `--input` body or GraphQL query file, a mutation without literal head and base or with conflicting ones, a `cd` into a non-git directory before the creation, a creation handed to `bash -c`, `eval`, `xargs` or an executor heredoc, a creation inside `$(...)` in a command that also changes directory, a `cd` to another directory in a command with a subshell, an unquoted `$(...)`, a pipe or a background `&`, a `cd` after `&&`/`||` or inside an `if`/`case`/loop, a directory change through `eval`, `source`, `.` or a function body, a bare relative `cd` while `CDPATH` is set, a `&<`/`&&<`/`&&>` operator before the creation, more command substitutions than the guard scans (64) |

What this means for consumer repos: after the `@stable` sync that carries this change, an over-limit pull request opened from an interactive session needs the owner's approval at the permission prompt; otherwise follow §31.B (plan, owner go, `ai:engine-claude` issue). Full rules: `.claude/docs/s31-pr-size-guard.md`.

### For contributors

The pipeline cannot write `.claude/**`. The hook, the doc and the `/seed-repo` command reach the live copies through the post-merge live-copy sync. `.claude/settings.json` is not part of that sync (it is in `.github/ai/claude_template_divergence.json`), and the settings parity tests fail when only the template changes. This change therefore adds the two `PreToolUse` entries (matchers `Bash` and `mcp__.*__create_pull_request`, command `python3 "$CLAUDE_PROJECT_DIR"/.claude/hooks/pr_size_guard.py`, timeout 30) to `.claude/settings.json` and `workflow-templates/.claude/settings.json` together in one hand edit; any later change to them must edit both copies the same way.
