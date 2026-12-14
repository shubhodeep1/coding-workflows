# CLAUDE.md §31.A: PR size guard, full reference

This is the full text of the enforcement paragraph at the end of CLAUDE.md
§31.A. CLAUDE.md keeps a short paragraph that points here. Both are binding;
where this file adds detail, follow it. It reaches consumer repos with the
rest of `.claude/` through the `@stable` sync.

## §31. Plan, Then Hand Off to the Pipeline (MANDATORY)

### A) Small fixes: enforcement

`.claude/hooks/pr_size_guard.py` is a `PreToolUse` hook in
`.claude/settings.json`, wired twice: under the matcher `Bash` and under the
matcher `mcp__.*__create_pull_request`. It checks pull request creation only:

- `gh pr create` (and its alias `gh pr new`);
- `gh api repos/<owner>/<repo>/pulls` with method POST, written explicitly or
  implied by `-f`/`-F`/`--input` without `-X GET`;
- `gh api graphql` carrying a `createPullRequest` mutation;
- the `create_pull_request` tool of any MCP server.

Pushing commits to an existing pull request (§12 review fixes) is not
checked. A call hidden in `$(...)`, backticks, `bash -c`, `eval` or another
executor is still measured, against the current branch.

**Measurement.** The hook runs git locally and makes no API call (§15). The
base is `origin/<base>` (or the default branch from
`refs/remotes/origin/HEAD`, falling back to `main`); the head is
`origin/<head>`, then the local branch, then `HEAD`. The diff is
`git diff --name-status -M <merge-base> <head>`, so a rename counts once.

**The §31.A rule.** A change is over the limit when any of these holds:

| Rule | Detail |
| --- | --- |
| More than 2 counted files | Not counted: `tests/**`, `**/test_*.py`, `**/*.test.*`, `changelog.d/*.md`, `agents.d/*.md` |
| A workflow changed | `.github/workflows/**`, top-level `workflow-templates/*.yml` |
| A DB contract changed | `db/contracts/**` |
| A new env var | An added line reads `os.getenv("X")`, `os.environ["X"]`, `os.environ.get("X")`, `process.env.X` or `${{ vars.X }}` and the name appears nowhere in the base tree |

`PR_SIZE_GUARD_MAX_FILES` (default `2`) can only tighten the file limit:
values `0`, `1` and `2` are honoured, anything else uses `2`.

**Decision.**

- A small change is allowed silently.
- A head named `claude/write-plan-*` whose diff touches only `docs/plans/`
  and `changelog.d/` / `agents.d/` fragments (a `/write-plan` plan PR) is
  allowed silently. The branch name alone is not enough, because the session
  picks it.
- Any other change, and a PR the hook cannot measure (another repository than
  the local `origin`, a fork head, a head or base ref it cannot resolve, a
  directory change it cannot follow), gets the harness permission prompt
  (`permissionDecision: "ask"`) in the `default`, `acceptEdits`, `plan` and
  `auto` permission modes. The reason names the PR title, the triggering rules
  and the counted files, and tells the session to follow §31.B.
- In every other mode (`bypassPermissions`, `dontAsk`, a missing or unknown
  mode) no person can answer a prompt, so the hook denies the call (exit 2,
  reason on stderr). The owner switches the session to Manual or Auto mode to
  approve the PR.

**Only the owner can allow an over-limit PR**, by approving that prompt for
that one PR. Nothing the session can write unlocks it: not a PR-body line, a
commit message, an env var, a branch name or another Claude's message. Do not
route around the guard (another tool, `curl`, editing the hook or the
settings); turning it off means removing it from `.claude/settings.json` in a
reviewed change, as with `pr_watch_guard.py`.

**Fail-open contract.** The hook fails open with a `systemMessage` warning
when the hook payload cannot be read, is invalid or non-object JSON, a git
command fails or times out (5 seconds each), the sibling
`gh_api_write_guard.py` parser cannot be loaded, or guard evaluation raises
an internal exception. Empty or whitespace-only hook input is treated as an
empty object and allowed silently because there is no tool payload to
evaluate.

`tests/test_pr_size_guard.py` covers the rule, the decisions and the wiring.
