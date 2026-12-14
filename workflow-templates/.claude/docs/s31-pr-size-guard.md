# CLAUDE.md §31.A: PR size guard, full reference

This is the full text of the enforcement paragraph at the end of CLAUDE.md
§31.A. CLAUDE.md keeps a short paragraph that points here. Both are binding;
where this file adds detail, follow it. It reaches consumer repos with the
rest of `.claude/` through the `@stable` sync.

## §31. Plan, Then Hand Off to the Pipeline (MANDATORY)

### A) Small fixes: enforcement

`.claude/hooks/pr_size_guard.py` is a `PreToolUse` hook for
`.claude/settings.json`, wired twice: under the matcher `Bash` and under the
matcher `mcp__.*__create_pull_request`, each with the command
`python3 "$CLAUDE_PROJECT_DIR"/.claude/hooks/pr_size_guard.py` and a 30-second
timeout. coding-workflows' live `.claude/settings.json` is listed in
`.github/ai/claude_template_divergence.json`, so the two entries go into the
live file and `workflow-templates/.claude/settings.json` together, in one hand
edit (the pipeline cannot write the live copy, and the settings parity tests
fail when only one copy changes). Until that edit lands the hook does not run.
It checks pull request creation only:

- `gh pr create` (and its alias `gh pr new`);
- `gh api repos/<owner>/<repo>/pulls` with method POST, written explicitly or
  implied by `-f`/`-F`/`--input` without `-X GET`;
- `gh api graphql` carrying a `createPullRequest` mutation;
- the `create_pull_request` tool of any MCP server.

Pushing commits to an existing pull request (§12 review fixes) is not
checked. A `gh` call behind `sudo`, `doas`, `timeout`, `nice` or `stdbuf`,
or inside `$(...)` or backticks, is read like a direct call. A PR creation
handed to `bash -c`, `eval`, `xargs`, an executor heredoc or another program
that does not pass its words unchanged has an unknown head and base, so it
makes the call unmeasurable. A read-only `gh api graphql` or `/pulls` GET
behind an executor is not a PR creation and is not checked.
The `-R`/`--repo` flag is read wherever it sits (`gh -R o/r pr create`,
`gh pr -R o/r create`, `gh pr create -R o/r`). A `cd` counts only for the PR
creations that run after it; a PR creation inside `$(...)` or backticks in a
command that also changes directory elsewhere is unmeasurable, because the
order is unknown. A `cd` to another directory in a command (or a
substitution body) that also holds a subshell `( ... )` or an unquoted
`$(...)` is not followed, because the guard cannot tell its scope; a PR
creation after it is unmeasurable. The same holds for a `cd` in a command
that also holds a pipe (`|`, `|&`) or a background `&` (redirections such as
`2>&1` or `&>file` do not count), and, in a command with `&&`, `||` or an
`if`/`case`/loop body, for a `cd` that is not the command's first one: it
may run in a subshell or not at all. `cd sub && gh pr create` is still
followed. A directory change that is not a `cd` command word is not
followed either: `eval`, `source` or `.` (they run text in the current
shell), or a `cd` word later in a command (`function f { cd x; }`). A bare
relative `cd` target (not `./`, `../` or absolute) is not followed when
`CDPATH` is set in the hook's environment or appears anywhere in the
command, because bash looks it up in `CDPATH` first. A `&<`, `&&<` or `&&>`
operator before a PR creation (bash reads a separator followed by a
redirect; the guard's parser would merge the two commands) makes the call
unmeasurable, and `&<` counts as a background `&`. A command with more command
substitutions than the guard scans (64 texts) is unmeasurable too.
`--input` and `-F query=@file` files are read from the directory an earlier
`cd` moved to.

**Measurement.** The hook runs git locally and makes no API call (§15). The
base is `origin/<base>` (or the default branch from
`refs/remotes/origin/HEAD`, falling back to `main`); an explicit base that
does not resolve locally makes the PR unmeasurable. The head is every commit
set the PR may carry: `origin/<head>` and the local branch (plus `HEAD` when
it is that branch), or, with no head given, local `HEAD` (which
`gh pr create` pushes) and `origin/<current branch>`; the changed paths of
all of them are counted together, so unpushed local commits are measured.
The diff is `git diff --name-status -M <merge-base> <head>`, so a rename
counts once. A REST `--input` body and a GraphQL query read with
`-F query=@file` are read from the file (up to 1 MiB); a body or query the
hook cannot read (stdin, a missing file) or a `createPullRequest` mutation
whose head and base are not written literally makes the PR unmeasurable.
Head and base are read only from the literals in the query itself: a
same-named `-f headRefName=` field does not replace them, and different
literals (or a literal plus a `$variable`) make the PR unmeasurable. The
env-var check reads the diff with 3 context lines, so a changed argument
under an unchanged `os.getenv(` line is still seen.

**The §31.A rule.** A change is over the limit when any of these holds:

| Rule | Detail |
| --- | --- |
| More than 2 counted files | Not counted: `tests/**`, `**/test_*.py`, `**/*.test.*`, `changelog.d/*.md`, `agents.d/*.md` |
| A workflow changed | `.github/workflows/**`, top-level `workflow-templates/*.yml` |
| A DB contract changed | `db/contracts/**` |
| A new env var | Added code reads `os.getenv("X")`, `os.environ["X"]`, `os.environ.get("X")`, `process.env.X` or `${{ vars.X }}` (also wrapped over several added lines) and the name appears nowhere in the base tree |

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
  and the counted files, and tells the session to follow §31.B. When one tool
  call opens several pull requests, every over-limit one is named and the
  reason says that approving the call allows all of them.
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
an internal exception. A git failure while checking for new env vars keeps
the path verdict: a PR already over the limit on files, workflows or
contracts still gets the prompt (or the deny). Empty or whitespace-only hook input is treated as an
empty object and allowed silently because there is no tool payload to
evaluate.

`tests/test_pr_size_guard.py` covers the rule, the decisions and the wiring.
