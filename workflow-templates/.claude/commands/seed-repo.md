Seed a **new consumer repository** so it runs the coding-workflows automation: given a target `owner/repo` in `$ARGUMENTS` (plus an optional profile — `core`, `standard`, or `full`; default **`standard`**), render the profile's wrapper workflows with the immutable commit behind the upstream **`stable`** release, copy the `.claude/` command/hook assets and root `CLAUDE.md` from that release, and land them in the target repo via a seed branch + PR. Set the target's `WORKFLOW_PROFILE` repo variable (after asking, §23.C), and register the repo in the library's `.github/ai/consumer_repos.json` (§14 — mandatory). After the seed PR and the library registration PR merge (the registration's `Propagate consumer secrets` run copies the consumer secrets), the existing `ai-update-workflows.yml` sync (daily 04:00 UTC cron + `@stable` `repository_dispatch`) owns all future updates and advances every installed wrapper to the next immutable release SHA — this command is **initial onboarding only** and is a no-op on an already-seeded repo.

$ARGUMENTS

## Procedure

1. **Parse `$ARGUMENTS`.** Extract the target `owner/repo` (required — if absent or ambiguous, stop and ask, §2). Extract an optional profile token: `core`, `standard`, or `full`; default **`standard`**. Any other profile word → stop and ask (§2) after listing the manifests that actually exist under `workflow-templates/profiles/` at the source ref. Remaining free text may carry modifiers: `no-register` (skip step 7 — flag the unmet §14 obligation prominently in the report), or `branch=<name>` (override the seed branch name). Naming the target repo in the invocation is the user's grant of write scope to that repo for this seeding (§23.C's "outside the scope the session was given" does not apply to it).

2. **Resolve the source.** Everything is read from `shubhodeep1/coding-workflows` at the **`refs/tags/stable`** release tag. Resolve that tag to its peeled commit as `UPSTREAM_SHA` and require exactly 40 hexadecimal characters; never accept a caller-supplied SHA without resolving the tag independently. Also load `scripts/workflow_wrapper_refs.py` from the same commit. Seeding from `main` would hand the consumer files the next sync immediately rewrites; never do it unless the free text explicitly says `@main`, and then say so in the report. If the current session *is* the library repo, run `git fetch --force --no-tags origin refs/tags/stable` and read from the resulting `UPSTREAM_SHA` (never from a dirty working tree), resolving `git rev-parse 'FETCH_HEAD^{commit}'`; otherwise resolve/fetch `refs/tags/stable` and each file via `mcp__github__get_file_contents` or `gh api` (§23.D).

3. **Preflight the target.** Confirm the repo exists and is writable (attach it via the session's repo-attachment mechanism when one exists, else `GH_TOKEN`, §23.D). Record its default branch and whether it is private. Also check whether the DigitalOcean runner fleet is deployed: the library's agents file (`agents.md` at `UPSTREAM_SHA`, read the same way as the templates) has a `runner-scaler` row in its `## DigitalOcean resources` table. Together these decide whether step 6 offers the fleet (item c). Then detect prior seeding — **any** of: `.github/workflows/ai-update-workflows.yml` exists in the target; the target is already listed in the library's `.github/ai/consumer_repos.json`; three or more `ai-*.yml` wrappers already present. If already seeded, **stop without writing**: report what was found, and point out that updates belong to the sync — to change the wrapper set, set/adjust the `WORKFLOW_PROFILE` repo variable (offer to do that, §23.C ask-first) rather than re-seeding.

4. **Compose the seed file set.** Keep non-wrapper assets byte-for-byte. For every wrapper, run the same release renderer as the automatic sync; never hand-edit or duplicate its regex:
   - Every wrapper listed in `workflow-templates/profiles/<profile>.txt` → run `scripts/workflow_wrapper_refs.py --input <source> --output <rendered> --sha "$UPSTREAM_SHA"` → target `.github/workflows/<same-name>`. The resulting reusable-workflow `uses:` line must end in `@<40-character SHA> # stable`, with no coding-workflows reusable-workflow `@stable` ref remaining.
   - **`workflow-templates/ai-update-workflows.yml` — always, whatever the profile.** The sync never creates this self-updater when it is absent, but refreshes an existing copy to the current release pin regardless of profile. Because `core`/`standard` manifests omit it, a seed without it never receives another update.
   - The whole `workflow-templates/.claude/` tree → target `.claude/` (commands, `docs/` (the CLAUDE.md reference files), `hooks/session-start.sh`, `hooks/pr_merge_status_guard.py`, `hooks/pr_watch_guard.py`, `hooks/pr_size_guard.py`, `hooks/gh_api_write_guard.py`, `settings.json`) — the same set the sync's ".claude/ assets" step mirrors afterwards.
   - Root `CLAUDE.md` → target root `CLAUDE.md`. In the library checkout `workflow-templates/CLAUDE.md` is a symlink to `../CLAUDE.md` — copy the **dereferenced content** (the sync uses `cp -L` for the same reason).
   If the target already has any of these paths with **different** content (e.g. its own root `CLAUDE.md`), do not overwrite silently — stop and ask (§2) with one batched question listing every collision and a recommended per-file action.

5. **Land the seed in the target repo.** Branch `seed/coding-workflows-<profile>` (or the `branch=` override) off the target's default branch; commit everything as one commit, `chore: seed coding-workflows automation (profile: <profile>)`; push with retry/backoff on network errors; open a **ready** PR against the default branch. The PR body lists the wrapper set, the `.claude/` assets, the profile, and the follow-up checklist from step 8. §19 applies: no auto-close keywords against any `ai:orchestrator-tracking` issue.

6. **Configure the target (one batched §2 Q/A — repo administration is ask-first, §23.C).** Ask a single batch covering: **(a)** set repo variable `WORKFLOW_PROFILE=<profile>` now (RECOMMENDED — the sync defaults to `full` when the variable is unset, so an unset variable silently widens a `core`/`standard` seed on the first cron run); **(b)** optionally dispatch the target's `ai-update-workflows.yml` once after the seed PR merges, as an immediate sync sanity check (a dispatch is §23.C territory, hence asked here). **(c)** run this repo's pipeline jobs on the DigitalOcean runner fleet (`docs/plans/digitalocean-runners-for-consumer-pipelines-plan.md`). Offer (c) **only** when the target is private and the fleet is deployed (step 3), and recommend it then. Never offer it for a public repository, where fork pull requests would run on the droplets, or for `shubhodeep1/coding-workflows`. When (c) is approved, run its four parts **in this order**, because a consumer that sets a variable before the scaler serves its label has jobs that queue forever and raise no alert:
   1. **App install (session when it holds a user token, else user).** Add the target to the GitHub App `shubhodeep1-runner-scaler`'s installation. With a user OAuth token (a local `gh` login), do it yourself: `PUT /user/installations/<installation id>/repositories/<target repository id>` (the App's installation on `shubhodeep1` is `183320451`; read the target's numeric id from `GET /repos/<owner/repo>`). Confirm the target is listed by `GET /user/installations/<installation id>/repositories`. A session without a user token (an App or Actions token gets 403 or 404 here) cannot: the user, or a Cowork session, adds it in the App's settings, then Install App, then the gear next to `shubhodeep1`, then add the repository. Put it in the checklist, and wait for the user to confirm it is done.
   2. **Scaler allowlist (session).** Add the target to the `RUNNER_SCALER_REPOS` env var of the App Platform app named in the `runner-scaler` row (read the current value, append the repo, keep every existing entry). This is an app spec change (§22.B); the (c) approval covers exactly this change. Confirm the redeploy is healthy: its log shows `RUNNER_SCALER outcome=started` with `dry_run=false` and a `repos=` count one higher than the previous deploy's `started` line (the service counts entries after dropping invalid and duplicate ones, so do not count the raw value), and no `outcome=config_invalid` line names the target. If the `started` line shows `dry_run=true`, the scaler creates no droplets and raises no queue alert: stop before part 3, leave `PIPELINE_RUNS_ON` unset, and report the status as `pending scaler dry run`.
   3. **Opt-in variable (session).** Only after parts 1 and 2 are confirmed, set the target's repo variable `PIPELINE_RUNS_ON=do-runner`. To back out at any point, unset it; new jobs return to GitHub-hosted runners at once.
   4. **Droplet size variables (session).** Two jobs can run on their own droplet size. Read the scaler app spec's `RUNNER_SCALER_SIZE_LABELS` (`<label>=<size>,...`) and set each variable only when the spec serves its label and the redeploy from part 2 logged no `outcome=config_invalid` line for `RUNNER_SCALER_SIZE_LABELS`:
      - `PIPELINE_RUNS_ON_POLL=do-runner-4gb`: the orchestrate poller (`orchestrate_poll.yml` job `poll`, peaks near 2 GB) on 4 GB droplets.
      - `PIPELINE_RUNS_ON_REVIEW_AGENT=do-runner-16gb`: the review agent (`review_autofix.yml` job `codex-agent`, fills 8 GB) on 16 GB droplets.

      A label the spec does not serve stays unset, and the job keeps `do-runner`; record it in the report as `not served`. Each variable only takes effect with `PIPELINE_RUNS_ON=do-runner`, and unsetting it moves the job back to `do-runner` at once. Fleet-wide settings (`RUNNER_SCALER_WARM_POOL`, `RUNNER_SCALER_WARM_POOL_MAX`, `RUNNER_SCALER_SIZE_LABELS`, droplet caps) already cover a new consumer: the warm pool splits by each repository's and size's recent jobs, so do not change them per seed.

   Perform the approved items yourself (§18 — never hand the user commands to run), apart from the App install in (c) part 1 when the session holds no user token. **Secrets are not part of this batch**: a successful registration (step 7) triggers the library's `Propagate consumer secrets` workflow, which copies `GH_PAT`, `CHECK_TRIAGE_ISSUES_TOKEN`, `OPENROUTER_API_KEY` and `TG_BOT_SECRET` into the target (its weekly run also fills in any that are still missing). Only for a `no-register` seed, or when the step-8 report records a failed propagation run or a `status=skipped_empty` line for a secret (the library secret is unset, so the run stays green without copying it), name the affected secrets for the user to add by hand in the target's Settings → Secrets and variables → Actions; secret values must never transit this chat. Also name the repo setting "Allow auto-merge" if they keep `ENABLE_AUTO_MERGE` at its `true` default.

7. **Register the consumer in the library (§14 — mandatory unless `no-register`).** Add `"owner/repo"` to the JSON array in `.github/ai/consumer_repos.json` in `shubhodeep1/coding-workflows`, preserving formatting and appending at the end. In a library session: commit on the session's designated working branch and open a PR to the default branch (or fold into that branch's existing open PR); from elsewhere: land it via a small API-driven PR. Remind the user in the report that the library's release-workflow `GH_PAT` must have `repo` scope on the new consumer for the `@stable` `repository_dispatch` to reach it. Registration is its own commit/PR — never mixed into the target repo's seed PR.

8. **Report.** Emit the [Output Format](#output-format): what was seeded, both PR links, config performed, and the remaining checklist ordered by what blocks what (merge seed PR → merge registration PR (its `Propagate consumer secrets` run copies the secrets; add them by hand only if that run fails, logs `status=skipped_empty` for a secret, or with `no-register`) → labels appear via `ai-sync-labels.yml` on its own triggers → daily sync takes over).

## Output Format

```
Target: <owner/repo> — profile: <core|standard|full> (default standard)
Source: shubhodeep1/coding-workflows@stable (<resolved SHA>)

Seeded (<N> files):
- .github/workflows/<wrapper>.yml  × <n>  (profile manifest + ai-update-workflows.yml)
- .claude/  (commands × <n>, docs × <n>, hooks × <n>, settings.json)
- CLAUDE.md

PRs:
- Seed:         <target PR URL>  (branch <name>, base <default branch>)
- Registration: <library PR URL>  (consumer_repos.json)  |  SKIPPED (no-register) — §14 unmet

Config:
- WORKFLOW_PROFILE=<profile>  set | declined | pending answer
- First sync dispatch         requested | declined | n/a (runs on daily cron)
- DigitalOcean runners        enabled | pending App install | pending scaler dry run | declined | not offered (public repo | fleet not deployed)
- Droplet sizes               PIPELINE_RUNS_ON_POLL=do-runner-4gb set | not served; PIPELINE_RUNS_ON_REVIEW_AGENT=do-runner-16gb set | not served | n/a (DigitalOcean runners not enabled)

Remaining checklist (user):
1. Merge the seed PR (and the registration PR).
2. Secrets (GH_PAT, CHECK_TRIAGE_ISSUES_TOKEN, OPENROUTER_API_KEY, TG_BOT_SECRET) are copied into <owner/repo> by the library's `Propagate consumer secrets` workflow when the registration PR merges; add a secret by hand only if that run fails, logs `status=skipped_empty` for it (the library secret is unset), or the repo was seeded with `no-register`.
3. Grant the library's release GH_PAT repo scope on <owner/repo> (for @stable dispatch).
4. [Enable "Allow auto-merge" if keeping ENABLE_AUTO_MERGE=true.]
5. [DigitalOcean runners, when pending: add <owner/repo> to the GitHub App `shubhodeep1-runner-scaler` and tell the session, which then adds it to `RUNNER_SCALER_REPOS` and sets `PIPELINE_RUNS_ON=do-runner` and the served size variables (`PIPELINE_RUNS_ON_POLL`, `PIPELINE_RUNS_ON_REVIEW_AGENT`), in that order. When pending scaler dry run, the target is already in `RUNNER_SCALER_REPOS` but `PIPELINE_RUNS_ON` stays unset: turning dry run off is a fleet-wide app spec change (`RUNNER_SCALER_DRY_RUN=false`, ask-first), and the variable is set only once a later `RUNNER_SCALER outcome=started` line shows `dry_run=false`.]
```

## Tool Access

- **`mcp__github__*`** — primary transport (§23.D): `get_file_contents` (`ref=<UPSTREAM_SHA>`) to read templates and probe the target, `create_branch` / `push_files` / `create_pull_request` to land the seed, `list_branches` for the default branch.
- **`gh api` via `GH_TOKEN`** (through `Bash`) — fallback when MCP is unavailable or scope-gated; REST over GraphQL (§23.D). Never echo the token (§23.E).
- **`Read` / `Grep` / `Glob` / `Bash`** — in a library session: read `workflow-templates/` at the resolved `UPSTREAM_SHA`, edit `consumer_repos.json`, and run the local git push for the registration change.
- **Repo attachment** — when the host session supports attaching repos, attach the target instead of reaching around the session's declared scope (§23.A).

## Rules

- **Standard is the default profile**; `core` and `full` only when named in `$ARGUMENTS`.
- **Always include `ai-update-workflows.yml`**, whatever the profile — the sync never creates its own updater, and a consumer without it is orphaned at its seed-day snapshot.
- **Always set `WORKFLOW_PROFILE`** (after the step 6 ask) when the profile is not `full` — unset, the first sync widens the wrapper set to `full`.
- **Stable-rendered wrappers; byte-identical other assets.** Render wrapper refs only through `scripts/workflow_wrapper_refs.py`; copy `.claude/` and `CLAUDE.md` byte-identically from `stable`. No hand edits, no `main`-sourced files (unless explicitly requested), no partial-profile cherry-picking — a manifest subset request other than the three named profiles is a §2 ask.
- **§14 is mandatory**: skipping registration requires an explicit `no-register` in `$ARGUMENTS` and a prominent flag in the report.
- **Idempotent by refusal**: an already-seeded target gets a report, not a second seed. Profile changes go through `WORKFLOW_PROFILE`, not re-seeding.
- **Two PRs, never mixed**: the seed PR in the target repo, the registration PR in the library. §19 (no auto-close keywords against `ai:orchestrator-tracking` issues) and §21 (merged-PR commit guard) apply to both.
- **DigitalOcean runners: last switch last.** Never set `PIPELINE_RUNS_ON=do-runner` before the GitHub App is installed on the target and the target is in the scaler's `RUNNER_SCALER_REPOS`. Never offer the fleet for a public repository or for `shubhodeep1/coding-workflows`.
- **Secrets never transit the chat.** Name them, point at the settings page; never ask the user to paste a value and never write one anywhere.
- **Stop and ask (§0/§2)** on: missing/ambiguous target, unknown profile, file collisions in the target, an unwritable target repo, or any state that makes the "already seeded" call unclear.
