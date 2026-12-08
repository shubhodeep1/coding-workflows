Hand the plan documented at the path / reference in `$ARGUMENTS` to the **AI orchestrator** (the unattended pipeline) for implementation, by dispatching the orchestrator's `workflow_dispatch` trigger with the plan fed in as the `project_description`. The orchestrator clarifies scope, decomposes the work into a dependency DAG of issues, opens a tracking issue, and ships each phase as its own PR. This command does **not** implement the plan in this session and opens **no** PR of its own — it kicks off the orchestrator and reports the dispatched run + tracking issue. To request the Claude engine for that hand-off, use `/implement-plan-claude` instead; neither command implements in this session. `$ARGUMENTS` is **free-form prose** that must resolve to a single plan markdown doc — typically a path like `docs/plans/<slug>-plan.md`, but it may also be a slug, a topic that matches one plan filename, or a GitHub reference (issue / PR) that links to the plan. Optional trailing prose (an emphasis to pass through to the orchestrator) is allowed but not required. **Bundle hand-off:** `$ARGUMENTS` may instead name 2–3 plan paths explicitly (typically the `Hand off:` line of an `/audit-plans` bundle recommendation); the plans are then dispatched together as **one** orchestrator project (see [Bundles](#bundles)).

$ARGUMENTS

## Procedure

1. **Resolve the plan doc.** Parse `$ARGUMENTS` for a path under `docs/plans/` (or elsewhere), a slug, or a reference that links to a plan. Resolve it to exactly one markdown file and `Read` it in full. If `$ARGUMENTS` is empty, matches no plan, or matches more than one and the intent is ambiguous, **stop and ask** which plan to hand off — never guess. If it names a GitHub issue / PR, fetch that first (see [Tool Access](#tool-access)) to find the linked plan file.
   - **Bundle.** When `$ARGUMENTS` names 2–3 plan paths explicitly, resolve each to exactly one file and `Read` every one in full; drop repeats of the same resolved file before applying any cap, and if fewer than 2 distinct plans remain, run the ordinary single-plan hand-off instead; steps 2–8 then run once for the whole bundle, per [Bundles](#bundles). A bundle is only ever built from explicitly named paths — a slug or topic that matches several plans is still the ambiguous case above. More than 3 plans, or more than 8 phases in total across their Phases & Merge Strategy sections (counted as `/audit-plans` step 6 counts them: a plan with no phase split counts as 1, and a partially-implemented plan counts only the phases still missing — a listed phase counts as missing unless the plan's own status markers or the repo show it has shipped), exceeds the bundle caps: **stop and ask** which plans to drop.

2. **Read enough context to compose an accurate hand-off.** Read the plan in full; `CLAUDE.md` is already loaded, so search `README.md` and `agents.md` at the repo root for relevant naming/context sections and read those instead of both files end to end. You specifically need the plan's title, its Summary, and its **Phases & Merge Strategy** section, so the dispatched description can tell the orchestrator to preserve the plan's phase split. This command makes no code changes, so `/db/contracts/*` reads are only needed if you must understand the plan's terminology.

3. **Resolve a remote-reachable reference to the plan (reference-only — do not inline the whole plan).** The orchestrator runs on the repo's default branch and reads `project_description` as prose. The decomposer has no shell; the orchestrator workflow itself fetches each referenced plan from the same repository (the default-branch checkout, else the named branch, else the named PR's head branch when the PR's head is this repository) and puts its text in the decomposer prompt. Resolve, in order of preference:
   - **On the default branch already** → reference the plan by its default-branch path.
   - **Committed on a branch, not yet merged** → ensure that branch is pushed to the remote (`git push -u origin <branch>` if it is local-only — retry transient network errors with exponential backoff 2s/4s/8s/16s, up to 4 retries). Find the plan's open PR if one exists (`mcp__github__list_pull_requests` with head=`<branch>`, or `gh pr list --head <branch> -R <owner>/<repo>`). Record path + branch + PR URL.
   - **Uncommitted / not reachable on the remote** → **stop and ask** the user to commit + push the plan (or point you at its branch / PR). The orchestrator cannot read a plan that exists only in the local working tree.
   Pushing the plan's branch is **not** opening a PR — this command still opens no PR of its own (the orchestrator owns all implementation PRs).

4. **Locate the orchestrator dispatch workflow.** Look in `.github/workflows/` and pick the first that exists:
   - `ai-orchestrate.yml` — the consumer-repo wrapper (calls `orchestrate.yml@stable`).
   - `internal-orchestrate.yml` — this library's own wrapper (calls `orchestrate.yml@main`).
   Both expose `workflow_dispatch` with a single required `project_description` input. If neither exists, **stop and report** that this repo has no orchestrator trigger wired (it is not orchestrator-enabled) — do not invent a trigger.

5. **Compose `project_description` (reference-only).** Build a single string with three parts:
   - **First line = a concise project title** derived from the plan's title. The orchestrator uses the first line of `project_description` as the tracking-issue title (`orchestrate.yml` reads `head -n 1`), so keep it ≤ ~200 chars and descriptive — a title, not an instruction.
   - **An instruction preamble** stating this is a *pre-written, already-clarified* implementation plan that is the authoritative spec: the orchestrator must read the FULL plan before decomposing, and must preserve the plan's existing **Phases & Merge Strategy** split (one independently-mergeable, production-safe PR per phase) when building the issue DAG.
   - **A reference block** in exactly this format, one group of lines per plan: `- Path: <repo-relative path under docs/>`, then `- Branch: <branch>` (omit when the plan is on the default branch), then `- PR: <url>` (omit, or write `none`, when there is no PR). The orchestrator workflow parses these lines to fetch the plan (at most 3 groups, 200 KiB per plan, same repository only); a reference in any other format is not fetched.
   Do **not** paste the plan's full body into `project_description` — keep it reference-only. For a bundle, see [Bundles](#bundles).

5a. **Plan security-audit guard (before any dispatch).** A plan amended by a security fix after dispatch is implemented from the old text (project #10895), so audit the plan head first. This step runs once per invocation (once for a bundle, covering every plan PR in it):
   - **Skip** it, with a one-line note for the report (`Security audit: skipped (on default branch)` or `skipped (no plan PR)`), when every plan is already on the default branch or no plan has a PR.
   - **Pick the audit workflow:** `security-audit.yml` (this library) or `ai-security-audit.yml` (consumer wrapper); both accept the `ref` and `pr_number` inputs. If neither exists, stop and report; do not dispatch the orchestrator.
   - **Dispatch the audit** for each plan PR: `gh workflow run <audit-file> -R <owner>/<repo> -f ref=<plan branch> -f pr_number=<plan PR>` (or `mcp__github__actions_run_trigger` with the same inputs). Just before the dispatch, note the time and record the plan PR's head SHA (`gh pr view <plan PR> -R <owner>/<repo> --json headRefOid -q .headRefOid`).
   - **Find the run:** poll `gh run list --workflow=<audit-file> --event=workflow_dispatch -R <owner>/<repo> -L 10 --json databaseId,url,displayTitle,createdAt` and take the newest run created at or after the dispatch whose `displayTitle` contains `(PR #<n>)`.
   - **Wait for it:** poll `gh run view <id> -R <owner>/<repo> --json status,conclusion` every 60 s, for at most 45 minutes.
   - **Fail closed.** A refused audit dispatch, no matching run, a conclusion other than `success`, or the 45-minute timeout means **stop and report** (the run URL and why); do **not** dispatch the orchestrator.
   - **Check the findings:** list open `ai:security` issues (`gh issue list --label ai:security --state open -R <owner>/<repo> -L 1000 --json number,title,url,body,author`) authored by the pipeline login, whose body starts with `<!-- ai:security-finding:` and names `- Pull request: #<plan PR>` or ``- Integration branch: `<plan branch>` ``, with a `- Severity:` of `high` or `critical`. If any exist, **stop and report** them (number, severity, URL); do **not** dispatch the orchestrator. Fix the findings on the plan branch, then re-run this command. **Fail closed** on an incomplete list too: if the listing fails, or returns 1000 issues (the limit, so more may exist), stop and report that the findings check could not complete; do **not** dispatch the orchestrator.
   - **Bind the audit to the plan head.** Right before step 6, re-read the plan PR's head SHA with the same command. If it differs from the SHA recorded before the audit dispatch, the audit did not cover the plan head the orchestrator would read: **stop and report** both SHAs; do **not** dispatch the orchestrator. Re-run this command to audit the new head.
   - Only a clean audit lets step 6 run. Record `Security audit: <run url> — clean` for the report.

6. **Dispatch the orchestrator.** Trigger the workflow chosen in step 4:
   - `gh workflow run <workflow-file> -R <owner>/<repo> -f project_description="$DESC"` (a multi-line value passed via a shell variable is fine), **or** `mcp__github__actions_run_trigger` with the workflow file as the `workflow_id` and `{ "project_description": "<DESC>" }` as the inputs.
   - `workflow_dispatch` runs from the default branch by definition — exactly where `orchestrate.yml@main` / `@stable` is meant to run.

7. **Capture the dispatched run + tracking issue.** `gh workflow run` does not return the run id, so resolve it: poll `gh run list --workflow=<workflow-file> --event=workflow_dispatch -R <owner>/<repo> -L 5 --json databaseId,url,status,createdAt` and pick the newest run created at/after your dispatch; record its URL. The orchestrator opens an `ai:orchestrator-tracking` issue early in the run — surface it if it has appeared (`mcp__github__search_issues`, or `gh issue list --label ai:orchestrator-tracking -R <owner>/<repo> -L 5 --json number,title,url,createdAt`), otherwise tell the user it will appear shortly and how to find it. Do **not** block for the whole orchestrator run — the dispatch is the deliverable.

8. **Report.** Emit the [Output Format](#output-format) in chat.

## Bundles

A bundle runs 2–3 related plans (as recommended by `/audit-plans` step 6) as **one** orchestrator project — one dispatch, one tracking issue, one issue DAG — so plans that touch the same code are sequenced inside the project instead of shipping one project after another. Steps 2–8 apply to the bundle as follows:

- **Step 2–3:** read every plan in full and resolve a remote-reachable reference for each one; if any plan is unreachable, or its branch / PR lookup fails and the reference cannot be verified, stop and ask before dispatching anything.
- **Step 5 — title line:** one concise project title covering the whole bundle (≤ ~200 chars), e.g. a shared theme followed by the member plans' short titles.
- **Step 5 — preamble:** state that the project implements N pre-written, already-clarified plans together, each the authoritative spec for its part; the orchestrator must read **every** plan in full before decomposing, preserve **each** plan's own Phases & Merge Strategy split (one independently-mergeable, production-safe PR per phase — never merge phases from different plans into one PR; for a partially-implemented plan, only the phases still missing), and add DAG dependencies between plans wherever one plan's phases depend on another's or touch the same files, so no two concurrently-open PRs change the same file. It must also tell the orchestrator to name every bundled plan's repo-relative path in the project summary it writes: the tracking-issue body is built from that summary, not from `project_description`, and `/audit-plans` step 6 finds a bundle's in-flight plans only through the paths the tracking issue names.
- **Step 5 — reference block:** one entry per plan (path, branch, PR URL), listed in dependency order (prerequisites first), in the same `- Path:` / `- Branch:` / `- PR:` group format, at most 3 groups.
- **Step 6–7:** exactly one dispatch and one tracking issue for the whole bundle — never one dispatch per plan.

## Output Format

```
Plan: <title>  (<plan path>)
Mode: AI orchestrator (dispatched — NOT implemented in this session)
Reference: path=<path>  branch=<branch>  PR=<url | none>
Security audit: <audit run url> — clean   (or: skipped (<reason>))
Dispatched: <workflow-file>  →  run <run url>
Tracking issue: <url>   (or: "will be opened by the orchestrator — watch for the ai:orchestrator-tracking issue")
Note: This command opened no PR and moved no doc. The orchestrator owns implementation, the per-phase PRs, and project completion (including archiving the plan to docs/completed/ when the project is verified done).
```

For a bundle, replace the `Plan:` and `Reference:` lines with one `Plan:` line and one `Reference:` line per bundled plan, in dependency order, preceded by `Bundle: <project title>  (N plans, one project)`.

No prose padding. A bare "dispatched, see Actions" is not acceptable — the user wants the plan, the reference, the dispatched run URL, and the tracking issue (or where it will appear).

## Tool Access

- **`mcp__github__*` MCP tools** — always available. `mcp__github__actions_run_trigger` to dispatch the orchestrator; `mcp__github__list_pull_requests` / `issue_read` / `search_issues` / `get_file_contents` / `list_branches` for the plan reference and tracking-issue lookup.
- **`gh` CLI** — the `GH_TOKEN` transport. Shared rules live in **CLAUDE.md §23** and are not restated here: availability and the nounset-safe auth check, the mandatory `-R <owner>/<repo>` flag, REST-over-GraphQL preference, token hygiene, and the self-serve-read / ask-first-mutation split (§23.A–E). Use `gh workflow run` to dispatch, `gh run list` to capture the run, and `gh repo view --json defaultBranchRef -q .defaultBranchRef.name -R <owner>/<repo>` for default-branch detection. The dispatch this command performs is the §23.C command-invoked carve-out — invoking this command *is* the approval, so don't re-ask before dispatching; the same invocation also approves the plan security-audit dispatch of step 5a (one per plan PR), and it is still only one orchestrator dispatch; every other §23.C operation (merging, force-push, deletions, repo/org administration) still needs the §2 Q/A ask.

Local file reads use `Read`; code search uses `Grep` / `Glob`; git + the dispatch use `Bash`.

## Rules

- **Hand off — do not implement.** This command's job is to dispatch the orchestrator, not to write code. `/implement-plan-claude` is the Claude-engine variant of this hand-off, not an in-session implementation command. If you find yourself editing source files, you are in the wrong command.
- **No PR, no doc move from this command.** The orchestrator owns every implementation PR and the plan's lifecycle. Do **not** move the plan to `docs/completed/` here — that would trip the plan-archival lint in `pr-checks.yml` (a PR adding to `docs/completed/` must reference a tracking issue with all checkboxes ticked, which is impossible before the orchestrator has shipped anything) and re-create the misleading "this plan is done" signal the gate exists to prevent (see `docs/postmortems/2026-05-18-project-2734-stall.md`). The orchestrator archives the plan itself when the project is verified complete.
- **Reference-only `project_description`.** Pass the plan's path + branch + PR URL and let the orchestrator read it; never inline the full plan body. Keeps the dispatch payload small and the plan single-sourced. A bundle passes one reference per plan, still reference-only.
- **Audit before dispatch, fail closed (step 5a).** When a plan has a PR, the orchestrator is dispatched only after that PR's `security-audit.yml` run on the plan head concludes `success` with no open high or critical finding on the plan PR. A failed, cancelled or timed-out audit, or an open finding, stops the command before the orchestrator dispatch. Invoking the command approves the audit dispatch.
- **One dispatch per invocation.** A bundle is one orchestrator project: dispatch once, never once per plan. Bundles hold 2–3 explicitly named plans and at most 8 phases in total (counted as in step 1, so a partially-implemented plan counts only its missing phases); beyond that, stop and ask.
- **First line is the tracking-issue title.** The orchestrator derives the tracking-issue title from the first line of `project_description` — make it a concise, descriptive project title (≤ ~200 chars), not an instruction or a path.
- **The plan must be reachable on the remote before dispatch** — default branch, a pushed branch, or an open PR. A plan that exists only in the local working tree cannot be read by the orchestrator: push it (a branch push is not a PR) or stop and ask.
- **§19 — auto-close keyword discipline.** The orchestrator's tracking issue carries `ai:orchestrator-tracking`; never reference it with `Fixes/Closes/Resolves` anywhere. This command opens no PR, but if you ever comment, use `Refs #N` / `Related to #N`.
- **Pick the orchestrator wrapper that exists** (`ai-orchestrate.yml` in consumer repos, `internal-orchestrate.yml` in this library). If neither is present the repo is not orchestrator-enabled — stop and report.
- **Default branch.** Resolve dynamically via `gh repo view --json defaultBranchRef -q .defaultBranchRef.name -R <owner>/<repo>`; do not hardcode `main`. `workflow_dispatch` always runs from the default branch.
- **If the plan is ambiguous, under-specified, or unreachable** such that handing it off correctly would require guessing, stop and ask (§0/§2) rather than dispatching a guess.
