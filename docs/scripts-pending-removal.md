# Scripts Pending Removal

Centralized registry of single-use scripts, long-running scripts, and
long-running supervisors that have a known future-removal condition.

Mandated by **§18.F** (`CLAUDE.md`) and **§20.F**
(`unattended_system_instructions.md`).

This is **one** living registry — do not create per-script removal
docs. Entries are added when a script is introduced and **removed**
from this file when the script itself is removed from the codebase.
Git history is the audit trail; there is no "removed" archive section.

## Entry Schema

Each entry MUST include all of the following fields. Use the per-script
block format below — tables collapse multi-line preflight checks.

- **Script path** — the script, supervisor entry point, or workflow
  file the entry is about (repo-relative path).
- **Introduced in** — PR number and date the script landed.
- **Type** — one of `single-use`, `long-running`, `supervisor`.
- **Removal trigger** — the concrete condition that makes removal
  safe. Examples:
  - `after backfill users_email_lowercase completes for all docs`
  - `when feature flag new_pricing_v2 is GA (100% rollout) for 30 days`
  - `when supervisor_v2 replaces supervisor_v1 in production`
  - `permanent — review annually` (use only when no sunset applies; do
    not omit the field)
- **Removal preflight checks** — explicit list of checks that MUST
  pass before the script is removed, to verify the script has already
  done its job. Each check names the exact command, query, or signal
  to inspect and the expected result / threshold. These checks protect
  against removing a script that hasn't finished its work.
- **Owner** — GitHub handle of the person / agent who owns the
  removal decision.

## Template

Copy this block when adding a new entry:

```markdown
### `path/to/script-or-workflow`

- **Introduced in:** #NNNN (YYYY-MM-DD)
- **Type:** single-use | long-running | supervisor
- **Removal trigger:** <concrete condition>
- **Removal preflight checks:**
  - `<exact command / query>` returns `<expected result>`.
  - `<signal to inspect>` shows `<expected threshold>`.
- **Owner:** @handle
```

## Entries

### `scripts/dependency_advisory_scan.py` + the "Scan npm lockfiles for dependency advisories" step of `.github/workflows/update_workflows.yml`

- **Introduced in:** PR for #12661 (2026-12-31)
- **Type:** long-running
- **Removal trigger:** permanent — review annually. The step is the only managed path that files an issue when npm publishes a high or critical advisory for a package a consumer runs; it goes only if another mechanism takes over that job.
- **Removal preflight checks:**
  - The `update_workflows` run logs of every repository in `.github/ai/consumer_repos.json` for the last 90 days contain no `DEPENDENCY_ADVISORY_SCAN` line with `outcome=filed` or `outcome=updated`: `grep -E 'DEPENDENCY_ADVISORY_SCAN outcome=(filed|updated)'` over the downloaded logs counts `0`.
  - No consumer has an open issue whose first line is `<!-- ai:dependency-advisories:v1 -->`: for each repo, `gh issue list -R <consumer> -s open --search 'in:body "ai:dependency-advisories:v1"' --json number --jq length` prints `0`.
  - The removal PR also drops `tests/test_dependency_advisory_scan.py`, the `docs/INVENTORY.md` line and the `DEPENDENCY_ADVISORY_SCAN_ENABLED` README row.
- **Owner:** @shubhodeep1

### `scripts/consumer_activation_gates.py` + the "Track consumer activation gates" step of `.github/workflows/update_workflows.yml`

- **Introduced in:** PR for #10806 (2026-12-07)
- **Type:** long-running
- **Removal trigger:** permanent — review annually. The step keeps every consumer's opt-in decisions for default-off features tracked; it goes only if consumer opt-in variables are retired or tracked by another mechanism.
- **Removal preflight checks:**
  - No consumer in `.github/ai/consumer_repos.json` has an open `consumer-gate-*` entry in its `ai:operator-step` issue: for each repo, `gh issue list -R <consumer> -l ai:operator-step -s open --json number` and its comments show no unticked `<!-- ai:operator-step:entry key=consumer-gate-` entry.
  - The `update_workflows` run logs of every consumer for the last 7 days contain `CONSUMER_ACTIVATION_GATES outcome=synced pending=0` (`grep -c CONSUMER_ACTIVATION_GATES` over the downloaded logs is at least 1 per consumer, with no `pending=` above 0).
  - The removal PR also drops `.github/ai/consumer_activation_gates.json`, `tests/test_consumer_activation_gates.py` (and its `ci.yml` entry), the `docs/INVENTORY.md` line, the README subsection and the Consumers table of `/deploy-activate` and `/verify-activation` (both copies).
- **Owner:** @shubhodeep1

### `scripts/workflow_failure_heal_recovery_scan.sh` + the `recovery-candidates` / `recovery-scan` jobs and `schedule` trigger of `.github/workflows/workflow-failure-heal-intake.yml`

- **Introduced in:** PR for #7333 (2026-10-13); extended with the heal plan-hold rescope mode (P3, Refs #12667, 2026-12-31)
- **Type:** single-use
- **Removal trigger:** two parts. (1) Markerless recovery: no open, pipeline-authored `ai:workflow-heal` issue without a scope marker for 30 consecutive days. The intake's creation guards (#7059, #6871) already refuse markerless bodies, so no new ones are filed. (2) Plan-hold rescope: no `heal_rescope` log line and no open heal issue with a `heal_scope_plan_out_of_scope` plan hold for 30 consecutive days, or the rescope mode has first moved to another scheduled job. Removing only the markerless recovery (part 1) keeps the script, both jobs, the `schedule` trigger, the `rescope_scan` intake origin, `heal-scope rescope-candidates`, `heal-scope-recovery rescope` and `heal-scope-rescope`; the whole entry goes only when part 2 also holds.
- **Removal preflight checks:**
  - The `recovery-candidates` job of `workflow-failure-heal-intake.yml` logs `heal_scope_recovery outcome=scan reason=listed count=0` (with `rescope=0` when the rescope switch is on) on every run of the last 30 days (`gh run list --workflow workflow-failure-heal-intake.yml --event schedule -R shubhodeep1/coding-workflows`).
  - `gh issue list -R shubhodeep1/coding-workflows -l ai:workflow-heal -s open --json number,body --jq '[.[] | select(.body | contains("ai:workflow-heal-scope") | not)] | length'` prints `0`.
  - The `recovery-scan` job logs of the last 30 days contain no `heal_scope_recovery outcome=replaced` or `outcome=attempt_failed` line.
  - For the rescope mode (part 2): the `recovery-scan` and intake job logs of the last 30 days contain no `WORKFLOW_HEAL heal_rescope` line, and `gh search issues --repo shubhodeep1/coding-workflows --state open --label ai:workflow-heal "heal_scope_plan_out_of_scope" --json number --jq length` prints `0`.
  - The removal PR also drops the `recovery_scan` origin and `REPORT_AUTH=reconstructed` from `scripts/workflow_failure_heal_intake.sh`, `heal-scope-recovery reconstruct` / `scan-marker` from `scripts/workflow_failure_heal.py`, `tests/test_workflow_failure_heal_recovery_scan.py` (and its `ci.yml` entry) and the `docs/INVENTORY.md` line; when part 2 holds it also drops the `rescope_scan` origin, `HEAL_SCOPE_RESCOPE_ENABLED`, `heal-scope rescope-candidates`, `heal-scope-recovery rescope` and the `heal-scope-rescope` operations.
- **Owner:** @shubhodeep1

### `scripts/sync_claude_live_copies.py` + `.github/workflows/sync-claude-live-copies.yml`

- **Introduced in:** #6118 (2026-10-05)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `gh api 'repos/shubhodeep1/coding-workflows/actions/workflows/sync-claude-live-copies.yml/runs?status=in_progress&per_page=1' --jq '.total_count'` returns `0` (no live-copy sync run is still active).
  - `gh api 'repos/shubhodeep1/coding-workflows/pulls?state=open&head=shubhodeep1:ai/sync-claude-live-copies&per_page=100'` returns `[]` (no unmerged live-copy sync PR).
  - `PYTHONDONTWRITEBYTECODE=1 python3 scripts/sync_claude_live_copies.py check` exits 0 on the default branch (no template/live drift at removal time).
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider tests/test_claude_template_live_parity.py` passes (the parity guard remains effective or has a tested replacement).
  - `rg -n 'sync_claude_live_copies\.py' .github/workflows scripts --glob '!scripts/sync_claude_live_copies.py'` shows no remaining caller after a replacement for the push-to-main sync has been wired in and verified.
- **Owner:** @shubhodeep1

### `scripts/workflow_failure_heal_report.sh` + `scripts/workflow_failure_heal_autofix_report.sh` + `scripts/workflow_failure_heal_intake.sh` + `scripts/workflow_failure_heal.py` + `.github/workflows/workflow_failure_heal.yml` + `.github/workflows/workflow-failure-heal-intake.yml`

- **Introduced in:** #4165 (2026-09-20)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `gh workflow view workflow-failure-heal-intake.yml -R shubhodeep1/coding-workflows` confirms the `repository_dispatch` (`workflow-failure-heal`) and `workflow_run` entry points still exist and still run `scripts/workflow_failure_heal_intake.sh`.
  - `gh api "repos/shubhodeep1/coding-workflows/issues?state=open&labels=ai:workflow-heal"` returns `[]` (no heal issue is waiting on the pipeline), or a replacement heal path owns those issues.
  - `rg -n 'ai-workflow-failure-heal.yml' workflow-templates/profiles/full.txt agents.md` shows the consumer wrapper is no longer delivered, i.e. consumers have been moved off the report path first.
  - `rg -n 'workflow_failure_heal_autofix_report.sh' .github/workflows/review_autofix.yml scripts/stage_workflow_support.sh` shows the review/autofix failure reporter step and its staging entry have been removed first.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_failure_heal.py` returns exit code 0.
- **Owner:** @shubhodeep1

### `scripts/workflow_failure_heal_queue.sh` + the "Wait for the heal intake queue" / "Leave the heal intake queue" steps of `.github/workflows/workflow-failure-heal-intake.yml`

- **Introduced in:** the PR "Queue heal intake reports instead of cancelling them" (2026-10-23)
- **Type:** long-running
- **Removal trigger:** permanent — review annually (or together with the heal intake in the entry above)
- **Removal preflight checks:**
  - `rg -n 'workflow_failure_heal_queue\.sh' .github/workflows` returns nothing, and both jobs of `workflow-failure-heal-intake.yml` use the shared `workflow-failure-heal-intake` concurrency group again (the `HEAL_INTAKE_QUEUE_ENABLED=false` behaviour).
  - `gh api "repos/shubhodeep1/coding-workflows/issues?state=open&labels=ai:heal-intake-queue"` returns at most the queue issue, and its comments hold no ticket younger than `HEAL_INTAKE_QUEUE_LEASE_SECONDS` (10800 s), so no run is waiting; then close that issue.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider tests/test_workflow_failure_heal.py` passes after `tests/test_workflow_failure_heal_queue.py` and the `heal-queue` subcommand are removed.
- **Owner:** @shubhodeep1

### `scripts/workflow_failure_heal_non_retryable_backfill.sh` + the "Backfill non-retryable autofix failure reports" step of `.github/workflows/review_autofix_sweep.yml` + the `non-retryable-backfill` job of `workflow-templates/ai-review.yml` + the reusable `.github/workflows/workflow_failure_heal_non_retryable_backfill.yml` that job calls

- **Introduced in:** the PR for #7291 (2026-10-14); the consumer job moved into the reusable workflow in the PR for #10476 (2026-12-01)
- **Type:** long-running
- **Removal trigger:** permanent — review annually (or together with the review/autofix reporter and heal intake in the entry above)
- **Removal preflight checks:**
  - The last 10 runs of `review_autofix_sweep.yml` log `WORKFLOW_HEAL_NON_RETRYABLE_BACKFILL outcome=complete ... dispatched=0` and no `pr=<n> outcome=skip reason=tick_cap` line (`gh run view <id> --log | grep WORKFLOW_HEAL_NON_RETRYABLE_BACKFILL`), so no undiagnosed non-retryable failure is still waiting on the backfill.
  - The same runs log no `outcome=warn reason=listing_truncated` line, or every rotated window has been covered with `dispatched=0`.
  - `rg -n 'workflow_failure_heal_non_retryable_backfill' .github/workflows workflow-templates` shows the sweep step, the consumer job and the reusable `workflow_failure_heal_non_retryable_backfill.yml` removed first (the reusable workflow only after consumers have synced an `ai-review.yml` without the job that calls it), and `workflow_failure_heal_non_retryable_backfill.yml` is dropped from `REPORT_IDENTITY_WORKFLOW_BY_KIND["autofix_failure"]` in `scripts/workflow_failure_heal.py`.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider tests/test_workflow_failure_heal.py` passes after the backfill selector and `tests/test_workflow_failure_heal_non_retryable_backfill.py` are removed.
- **Owner:** @shubhodeep1

### `scripts/promote_main_cycle.sh` + `scripts/apply_analysis_on_main.sh` + the `cycle` job of `.github/workflows/promote-main-to-stable.yml`

- **Introduced in:** #4134 (2026-09-19)
- **Type:** supervisor
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `gh workflow view promote-main-to-stable.yml -R shubhodeep1/coding-workflows` confirms the daily schedule still exists and the `cycle` job still runs `scripts/promote_main_cycle.sh`.
  - `gh api "repos/shubhodeep1/coding-workflows/issues?state=open&labels=ai:orchestrator-tracking,ai:comprehensive-test-pending"` returns `[]` (no proving or verifying run in flight).
  - `git ls-remote origin refs/heads/main 'refs/tags/stable^{}'` shows no code change on `main` since the tag, or a replacement promotion path is live.
  - `GITHUB_REPOSITORY=shubhodeep1/coding-workflows GH_TOKEN=<token> bash scripts/stable_hold.sh read` prints `inactive` (no stable rollback hold is pausing the cycle, #9342).
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_promote_main_cycle.py tests/test_apply_analysis_on_main.py tests/test_orchestrate_poll_promote_cycle.py` returns exit code 0.
  - `gh issue list -R shubhodeep1/coding-workflows --label ai:workflow-heal --state open --search 'in:title "Release blocker: cycle_"' --json number,title` returns no issue whose title starts with `Release blocker: cycle_` (no cycle release-blocker report from `promote_main_cycle.sh` is still open).
- **Owner:** @shubhodeep1

### `scripts/auto_release_stable.sh` + `.github/workflows/auto-release-stable.yml`

- **Introduced in:** #4134 (2026-09-19)
- **Type:** supervisor
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `gh workflow view auto-release-stable.yml -R shubhodeep1/coding-workflows` confirms the 6-hourly schedule still exists and still runs `scripts/auto_release_stable.sh`.
  - `git ls-remote origin refs/heads/stable 'refs/tags/stable^{}'` prints the same commit for both refs (nothing on the `stable` branch is waiting for a release).
  - `gh api "repos/shubhodeep1/coding-workflows/actions/workflows/test-and-mark-stable.yml/runs?per_page=1"` shows the latest run was not dispatched by the schedule, i.e. a replacement release path is live.
  - `GITHUB_REPOSITORY=shubhodeep1/coding-workflows GH_TOKEN=<token> bash scripts/stable_hold.sh read` prints `inactive`. While a stable rollback hold is active (#9342) the `stable` branch is ahead of the tag by design, so the same-commit check above does not apply until a release clears the hold.
  - `gh issue list -R shubhodeep1/coding-workflows --label ai:workflow-heal --state open --search "Release blocker in:title"` returns no issue titled `Release blocker: last_gate_failed on stable`, `Release blocker: release_in_flight on stable` or `Release blocker: stable_release_stale on stable` (no release-blocker report from this script is still being healed).
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_auto_release_stable.py` returns exit code 0.
- **Owner:** @shubhodeep1

### `scripts/propagate_consumer_secrets.sh` + `.github/workflows/propagate-consumer-secrets.yml`

- **Introduced in:** #6709 (2026-10-08); weekly only-missing schedule added in #6712 (2026-10-08)
- **Type:** supervisor
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `gh workflow view propagate-consumer-secrets.yml -R shubhodeep1/coding-workflows` shows the push trigger on `.github/ai/consumer_repos.json` and the weekly schedule.
  - For each entry in `.github/ai/consumer_repos.json`, `gh secret list -R <consumer> --json name` lists `CHECK_TRIAGE_ISSUES_TOKEN`, `GH_PAT`, `OPENROUTER_API_KEY` and `TG_BOT_SECRET`.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_propagate_consumer_secrets.py` returns exit code 0.
- **Owner:** @shubhodeep1

### `scripts/workflow_retro.py`

- **Introduced in:** #3532 (2026-06-26)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `gh workflow view workflow-log-analysis.yml -R shubhodeep1/coding-workflows` confirms the scheduled retro path still exists and still invokes `scripts/workflow_retro.py`.
  - `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_workflow_retro.py` returns exit code 0 after the focused retro-script assertions pass.
  - `rg -n 'workflow_retro\.py' .github/workflows/workflow-log-analysis.yml tests/test_workflow_retro.py` shows the live scheduled caller plus its focused contract coverage.
- **Owner:** @shubhodeep1

### `scripts/validation_discovery_bootstrap.py` + `.github/workflows/validation-refresh.yml` discovery dispatch

- **Introduced in:** claude/eloquent-ramanujan-5Mud6 (2026-05-26)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `gh workflow view validation-refresh.yml -R shubhodeep1/coding-workflows` confirms the scheduled cron is still active and the workflow still references `scripts/validation_discovery_bootstrap.py`.
  - `python3 scripts/ai_memory.py validation-discovery get --repo <consumer> --enabled` returns a recent (within last 30 days) `success_*` entry for every consumer in `.github/ai/consumer_repos.json`, meaning every consumer has a committed `.ai/validate.yml` that discovery has audited at least once.
  - `gh pr list --repo <consumer> --label automation:validate-bootstrap --state open` returns an empty list for every consumer (no open discovery PRs pending reviewer action).
  - Removing this code path means daily discovery dispatch stops; ensure consumers' committed manifests are correct and stable before doing so.
- **Owner:** @shubhodeep1

### `scripts/render_prompt.sh`

- **Introduced in:** #3045 (2026-06-02)
- **Type:** single-use
- **Removal trigger:** when automated callers invoke `scripts/render_prompt.py` directly and no live workflow or script path still invokes `scripts/render_prompt.sh`.
- **Removal preflight checks:**
  - `rg -n 'render_prompt\.sh' .github/workflows scripts --glob '!scripts/render_prompt.sh'` returns no live caller matches.
  - `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_render_prompt_foundation.py` returns `OK: render prompt foundation assertions hold`.
  - `rg -n 'render_prompt\.py' .github/workflows scripts --glob '!scripts/render_prompt.sh'` shows the direct Python-renderer callers or staging references that replace the shim path.
- **Owner:** @shubhodeep1

### `scripts/stage_workflow_support.sh`

- **Introduced in:** codex/issue-3186 (2026-06-07); extended in #3211 (2026-06-07)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `rg -n 'stage_workflow_support\.sh' .github/workflows/review_autofix.yml .github/workflows/validate.yml` returns the shared helper invocation from both workflow staging steps.
  - `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_semble_contract.py` returns `OK: review_autofix Semble contract assertions hold`.
  - `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_validate_workflow_validate_bootstrap.py` returns exit code 0 after the validate bootstrap contract assertions pass.
  - `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_workflow_overlay_core.py` returns exit code 0 after the shared-helper overlay staging assertions pass.
  - `PYTHONDONTWRITEBYTECODE=1 python3 scripts/check_workflow_script_refs.py` returns `All workflow script references resolve to existing files.`
- **Owner:** @shubhodeep1

### `scripts/stage_support_for_phase.sh`

- **Introduced in:** ai/issue-8292 (2026-10-29)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `rg -n 'stage_support_for_phase\.sh' .github/workflows` returns no live caller matches.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider tests/test_support_script_single_source.py` passes after its fixtures are removed with the helper.
  - `PYTHONDONTWRITEBYTECODE=1 python3 scripts/check_workflow_script_refs.py` returns `All workflow script references resolve to existing files.`
- **Owner:** @shubhodeep1

### `scripts/review_collect_pr_metadata.sh`

- **Introduced in:** ai/issue-3203 (2026-06-07)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `rg -n 'review_collect_pr_metadata\.sh' .github/workflows/review_autofix.yml .github/workflows/internal-review.yml` shows the live bootstrap entry and the delegated workflow callsite.
  - `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_autofix_review_pipeline_contract.py` returns `OK: review_autofix review-pipeline plumbing contract holds`.
  - `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_test_and_mark_stable_alt_model_cleanup_pr_selector.py` returns `4 passed`.
- **Owner:** @shubhodeep1

### `scripts/check_failure_triage.sh` + `.github/workflows/check_failure_triage.yml`

- **Introduced in:** claude/llm-pr-check-resolution-7vjfvi (2026-06-28)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `rg -n 'check_failure_triage\.sh' .github/workflows/check_failure_triage.yml` shows the reusable workflow still stages and invokes the script.
  - `rg -n 'check_failure_triage\.yml' .github/workflows/internal-check-failure-triage.yml workflow-templates/ai-check-failure-triage.yml` shows both the self-hosting (`@main`) and consumer (`@stable`) wrappers still call the reusable workflow.
  - `PYTHONDONTWRITEBYTECODE=1 pytest -q tests/test_check_failure_triage_workflow_security.py` confirms trusted prompt staging, credential-free diagnosis, and fine-grained-token issue posting remain separated.
  - `PYTHONDONTWRITEBYTECODE=1 python3 scripts/check_workflow_script_refs.py` returns `All workflow script references resolve to existing files.`
  - The feature is on by default, so removal requires confirming no consumer still wants it: for every consumer in `.github/ai/consumer_repos.json`, `gh variable list --repo <consumer>` shows `CHECK_FAILURE_TRIAGE_ENABLED` is explicitly `false` (the repo has opted out) before removing it.
- **Owner:** @shubhodeep1

### `.github/workflows/workspace-cache-maintenance.yml`

- **Introduced in:** #3066 (2026-06-02)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `gh workflow view workspace-cache-maintenance.yml -R shubhodeep1/coding-workflows` confirms the workflow still exists and still has a scheduled nightly cron.
  - `gh run list --workflow workspace-cache-maintenance.yml --limit 5 -R shubhodeep1/coding-workflows` shows recent scheduled/manual runs completing with `success`.
- `gh cache list --repo shubhodeep1/coding-workflows --limit 100 --key workspace-v1- --sort created_at --order desc` still shows bounded workspace cache families (newest 3 retained per family) so the maintenance job remains operationally useful.
- **Owner:** @shubhodeep1

### `scripts/assemble_agents.py`

- **Introduced in:** claude/elegant-mendel-5pli2i-agents-fragments (2026-10-10)
- **Type:** long-running
- **Removal trigger:** permanent — review annually. The script is the only thing that folds `agents.d/` fragments into `agents.md` (this repo) and `AGENTS.md` (consumers); removing it without a replacement strands every fragment and hides the documentation it carries from the next release.
- **Removal preflight checks:**
  - `rg -n 'assemble_agents\.py' .github/workflows/ scripts/build_static_context.sh` returns no hits — no release step, consumer sync, CI check, staging list or static-context reader still uses it.
  - `ls -A agents.d/` shows only `README.md` in this repo, and the same holds for every repo in `.github/ai/consumer_repos.json` — no unassembled fragment would be stranded.
  - `rg -n 'agents\.d' CLAUDE.md prompts/mode-implement.txt prompts/_templates/mode-implement.txt` returns no hits — §30 and both implement prompts have been migrated, so agents are no longer told to write fragments nothing will fold.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_assemble_agents.py tests/test_agents_fragment_contract.py` — both suites removed or migrated with the script.
- **Owner:** @shubhodeep1

### `scripts/assemble_changelog.py`

- **Introduced in:** claude/validate-consumer-issue-1zebie (2026-08-06)
- **Type:** long-running
- **Removal trigger:** permanent — review annually. The script is the only thing that folds `changelog.d/` fragments into `CHANGELOG.md`; removing it without a replacement strands every fragment and silently stops changelog assembly in this repo and in all 12 consumers listed in `.github/ai/consumer_repos.json`.
- **Removal preflight checks:**
  - `rg -n 'assemble_changelog\.py' .github/workflows/` returns no hits — no workflow (release-time in `mark-stable.yml` / `test-and-mark-stable.yml`, consumer-side in `update_workflows.yml`) still invokes it.
  - `ls -A changelog.d/` shows only `.gitkeep` in this repo, and the same holds for every repo in `.github/ai/consumer_repos.json` — no unassembled fragment would be stranded by the removal.
  - `rg -n 'changelog\.d' CLAUDE.md prompts/mode-implement.txt prompts/_templates/mode-implement.txt` returns no hits — §20 and both implement prompts have been migrated to whatever replaces the fragment workflow, so agents are no longer told to write fragments nothing will fold.
  - `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_assemble_changelog.py && PYTHONDONTWRITEBYTECODE=1 python3 tests/test_changelog_fragment_contract.py` — both suites removed or migrated alongside the script rather than left asserting a mechanism that no longer exists.
- **Owner:** @shubhodeep1

### `.github/workflows/opencode-live-smoke.yml`

- **Introduced in:** #3858 (2026-08-27)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `rg -n 'opencode-live-smoke\.yml' .github/workflows workflow-templates scripts --glob '!.github/workflows/opencode-live-smoke.yml'` returns no matches.
  - `rg -n 'opencode|OPENCODE_' .github/workflows .github/actions scripts` confirms no remaining OpenCode runtime references before the workflow is removed.
- **Owner:** @shubhodeep1

### `scripts/opencode_helpers.sh`

- **Introduced in:** #3858 (2026-08-27)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `rg -n 'opencode_helpers\.sh' .github/workflows scripts --glob '!scripts/opencode_helpers.sh'` returns no matches.
  - `rg -n 'opencode|OPENCODE_' .github/workflows .github/actions scripts` confirms no remaining OpenCode runtime references before the helper is removed.
- **Owner:** @shubhodeep1

### `scripts/write_opencode_config.sh`

- **Introduced in:** #3858 (2026-08-27)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `rg -n 'write_opencode_config\.sh' .github/workflows scripts --glob '!scripts/write_opencode_config.sh'` returns no matches.
  - `rg -n 'opencode|OPENCODE_' .github/workflows .github/actions scripts` confirms no remaining OpenCode runtime references before the helper is removed.
- **Owner:** @shubhodeep1

### `scripts/ai_engine_fallback_report.sh`

- **Introduced in:** #6705 (2026-10-07), plan item 3e of `docs/plans/unattended-claude-pipeline-completion-plan.md` (Refs #6664)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `git grep -n ai_engine_fallback_report.sh .github/workflows` returns no callers.
  - `git grep -n AI_ENGINE_FALLBACK_POLICY scripts/ai_engine.sh` returns no matches (the fallback policy was removed).
  - `gh issue list --repo shubhodeep1/coding-workflows --label ai:workflow-heal --state open --search engine_fallback_refused` returns no issues.
- **Owner:** @shubhodeep1

### `workflow-templates/.claude/hooks/prepush_affected_tests.py`

- **Introduced in:** PR for #7137 (2026-10-11)
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the pre-push affected-test gate: the interactive `PreToolUse` hook and stamp, and (from plan phases P3-P5) every AI push path run it. Removing it drops the only pre-push test run.
- **Removal preflight checks:**
  - `grep -rn prepush_affected_tests .github/workflows scripts workflow-templates` returns no callers other than this file and `scripts/prepush_test_gate_run.sh`.
  - `workflow-templates/.claude/settings.json` and `.claude/settings.json` no longer register the `prepush_affected_tests.py hook` command, in this repo and in every repo in `.github/ai/consumer_repos.json`.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_prepush_affected_tests.py` is removed or migrated with the module.
- **Owner:** @shubhodeep1

### `scripts/prepush_test_gate_run.sh`

- **Introduced in:** PR for #7137 (2026-10-11)
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the only credential-free container path for running PR tests before an AI push (plan phases P3-P5 call it).
- **Removal preflight checks:**
  - `grep -rn prepush_test_gate_run .github/workflows scripts workflow-templates` returns no callers.
  - `docs/INVENTORY.md` row and the `tests/test_prepush_affected_tests.py` wrapper tests are removed in the same PR.
- **Owner:** @shubhodeep1

### `scripts/implement_step_prepush_test_gate.sh`

- **Introduced in:** PR for #8190 (2026-10-26)
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the implement-side caller of the pre-push affected-test gate (plan phase P3); removing it stops AI implement runs from testing their change before push.
- **Removal preflight checks:**
  - `grep -rn implement_step_prepush_test_gate .github/workflows scripts` returns no callers other than this file.
  - `tests/test_implement_prepush_test_gate.py` is removed in the same PR.
  - The README note "Pre-push affected-test gate (in-job, issue #8190)" and the `PREPUSH_TEST_GATE_*` variable rows are removed in the same PR.
- **Owner:** @shubhodeep1

### `scripts/review_autofix_step_prepush_test_gate.sh`

- **Introduced in:** PR for #8201 (2026-10-26)
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It runs the pre-push affected-test gate for review autofix, the conflict resolver and the workflow-heal editor (plan phase P4); removing it stops those paths from testing their change before push.
- **Removal preflight checks:**
  - `grep -rn review_autofix_step_prepush_test_gate .github/workflows scripts` returns no callers other than this file (today: `review_autofix.yml`, `scripts/review_conflict_resolve.sh`, `scripts/heal_isolated_implement.sh`, `scripts/stage_workflow_support.sh`).
  - `tests/test_review_prepush_test_gate.py` is removed in the same PR, and the "Pre-push affected-test gate" entry leaves `tests/review_autofix_step_scripts.py`.
  - `grep -n -- '--repair-turn' scripts/review_apply_fixes.sh` and `grep -n -- '--extra-allowed-file' scripts/check_resolver_diff.sh` are either removed with it or still have another caller.
- **Owner:** @shubhodeep1

### `scripts/consumer_health_check.sh` + `scripts/consumer_health_check.py` (daily step in `.github/workflows/orchestrate_poll.yml`)

- **Introduced in:** #7415 (2026-10-15)
- **Type:** long-running
- **Removal trigger:** permanent — review annually
- **Removal preflight checks:**
  - `gh api 'repos/shubhodeep1/coding-workflows/issues?state=open&labels=ai%3Aconsumer-health&per_page=100' --jq length` returns `0` (no consumer problem is still being tracked), or a replacement check owns those issues.
  - `rg -n 'consumer_health_check' .github/workflows scripts --glob '!scripts/consumer_health_check.*'` lists only the four `orchestrate_poll.yml` steps, so they are removed together with the scripts.
  - A replacement that watches the same four signals (inactivity-disabled wrappers, manually disabled wrappers, silent pollers, tracking issues near the comment cap) is wired into the scheduler and has run green for 7 days.
- **Owner:** @shubhodeep1

### `scripts/heal_reproduce.sh`

- **Introduced in:** PR for #8474 (2026-10-30), Refs #8434
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the shared helper that runs a heal's failing tests at the failing SHA and the last green SHA in the pre-push gate container (plan P2); the heal intake and the heal editor call it behind `WORKFLOW_HEAL_REPRODUCE_ENABLED`.
- **Removal preflight checks:**
  - `grep -rn heal_reproduce .github/workflows scripts` returns no callers other than this file.
  - `tests/test_heal_reproduce.py` (and `tests/test_heal_reproduce_docker_e2e.py`, with their `ci.yml` entries) is removed in the same PR.
- **Owner:** @shubhodeep1

### `scripts/workflow_failure_heal_verify.sh`

- **Introduced in:** PR #8589 (2026-11-01), for #8583, Refs #8434
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the post-merge check (plan P7) that reopens a heal issue whose fix did not hold; the `heal-verify` job of `.github/workflows/workflow-failure-heal-intake.yml` runs it hourly behind `WORKFLOW_HEAL_VERIFY_ENABLED`.
- **Removal preflight checks:**
  - The `heal-verify` job is removed from `.github/workflows/workflow-failure-heal-intake.yml` in the same PR.
  - `grep -rn workflow_failure_heal_verify .github/workflows scripts` returns no callers other than this file.
  - `tests/test_workflow_failure_heal_verify.py` (and its `ci.yml` entry), the `docs/INVENTORY.md` line and the `heal-verify` entry in `tests/test_review_autofix_sweep_zero_candidate_fast_exit.py` are removed in the same PR.
- **Owner:** @shubhodeep1

### `scripts/heal_port_to_default.sh`

- **Introduced in:** PR #8636 (2026-11-01), for #8635, Refs #8434
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the post-merge port check (plan P6 step 2, decision D4) that files a heal issue on the default branch when a heal merged into `stable` still applies there; the "Open heal port issue on the default branch" step of `.github/workflows/issue_pr_status.yml` runs it, in this repository only, behind `WORKFLOW_HEAL_CODE_REF_ROUTING_ENABLED`.
- **Removal preflight checks:**
  - `grep -rn heal_port_to_default .github/workflows scripts` returns no callers other than this file (remove the `issue_pr_status.yml` step and its fetch block first).
  - No open issue carries its port marker: `gh issue list -R shubhodeep1/coding-workflows -l ai:workflow-heal -s open --search 'in:body "Ported from heal:"' --json number --jq length` prints `0`.
  - `tests/test_heal_port_to_default.py` (and its `ci.yml` entry) and the `heal-port` subcommand of `scripts/workflow_failure_heal.py` are removed in the same PR.
- **Owner:** @shubhodeep1

### `.github/workflows/nightly-validation-selftest.yml` (`runner-image-canary` job)

- **Introduced in:** PR for #9422 (2026-11-13), Refs #9421
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the nightly job that calls `.github/workflows/ci.yml` (its `workflow_call` trigger) with `runner_image: ubuntu-latest`, so a GitHub runner image change fails one Nightly run (and files one heal issue through `.github/workflows/workflow-failure-heal-intake.yml`) before the `ubuntu-26.04` pin moves. Remove it only if hosted jobs stop pinning a runner label. `RUNNER_IMAGE_CANARY_ENABLED=false` turns it off without removal.
- **Removal preflight checks:**
  - `grep -rn "ubuntu-26.04" .github/workflows workflow-templates` returns no `runs-on` line, neither the literal `runs-on: ubuntu-26.04` nor the `ci.yml` fallback `runs-on: ${{ inputs.runner_image || 'ubuntu-26.04' }}` (nothing is pinned any more, so there is no pin for the canary to protect).
  - The `runner-image-canary` job, the `workflow_call` trigger and `runner_image` input of `.github/workflows/ci.yml`, and its "Runner-image canary system python smoke" step are removed in the same PR.
  - `tests/test_runner_image_pin_contract.py` (and its `ci.yml` entry) and `.github/actionlint.yaml` are removed or updated in the same PR.
- **Owner:** @shubhodeep1

### `scripts/chatgpt_codex_relay.py` + the `chatgpt/` review-panel slot (`run_chatgpt_reviewer` in `scripts/review_run_reviewers.sh`, the `chatgpt` engine of `scripts/review_untrusted_sandbox.sh`, the "ChatGPT pool token" step of `.github/workflows/review_autofix.yml`)

- **Introduced in:** PR for #9044 (2026-11-08), Refs #8969
- **Type:** long-running
- **Removal trigger:** when the review panel no longer has a `chatgpt/` slot (the ChatGPT account reviewer trial ends or the slot is retired).
- **Removal preflight checks:**
  - `REVIEWER_MODELS` in `.github/workflows/review_autofix.yml` and `.github/ai/chatgpt_pool.json` on `main` and `stable` reference no `chatgpt/` slot, and `gh variable get REVIEWER_CHATGPT_SLOT_ENABLED -R shubhodeep1/coding-workflows` is unset or `false`.
  - The broker's `GET /v1/chatgpt/status` (`.github/actions/chatgpt-pool-token` with `mode: status`) shows no account read in the last 7 days.
  - `grep -rn "chatgpt_codex_relay\|run_chatgpt_reviewer\|chatgpt-slot" .github/workflows scripts` returns no callers other than the files removed in the same PR, and `tests/test_review_chatgpt_reviewer_slot.py` (and its `ci.yml` entry) go with them.
- **Owner:** @shubhodeep1

### `scripts/cs_bridge_query.sh`

- **Introduced in:** PR for #9440 (2026-11-13), Refs shubhodeep1/tele-funtoken-msg-scoring#5238
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the only path from the CS ticket investigation (`.github/workflows/cs_investigate.yml`, run by `scripts/cs_investigate.sh`) and the Telegram group pool analysis (`.github/workflows/tg_group_pool.yml`, run by `scripts/tg_group_pool.sh`, #10889) to the agent DB bridge: it fetches the `agent-db-bridge` OIDC token on the runner and sends one request to the fixed bridge host.
- **Removal preflight checks:**
  - `rg -n "cs_bridge_query" .github scripts` returns only the lines being removed in the same PR (the `cs_investigate.sh` and `tg_group_pool.sh` callers and their `source` lines).
  - `gh run list -R shubhodeep1/tele-funtoken-msg-scoring --workflow ai-cs-investigate.yml --created ">=$(date -u -d '30 days ago' +%F)" --json databaseId --jq length` prints `0` (no `cs_investigate.yml` run in the last 30 days), for every caller repo.
  - `gh run list -R shubhodeep1/tele-funtoken-msg-scoring --workflow ai-tg-group-pool.yml --created ">=$(date -u -d '30 days ago' +%F)" --json databaseId --jq length` prints `0` (no `tg_group_pool.yml` run in the last 30 days), for every caller repo.
  - `tests/test_cs_bridge_query.py` (and its `ci.yml` entry) is removed in the same PR.
- **Owner:** @shubhodeep1

### `scripts/plan_scope_block_route.sh` + the "Route planning scope block" step of `.github/workflows/plan.yml`

- **Introduced in:** PR for #9534 (2026-11-23), Refs #9503
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It runs as a step of the existing planning workflow on every blocked plan, never by hand, and is the only path that turns a missing-scope planning block into an `override_guard` offer.
- **Removal preflight checks:**
  - `rg -n "plan_scope_block_route" .github scripts` returns only the lines being removed in the same PR.
  - No `PLAN_SCOPE_BLOCK outcome=routed` log line in plan runs from the last 30 days (`gh run list --workflow plan.yml --created ">=$(date -u -d '30 days ago' +%F)"` and grep each run's log).
  - `tests/test_plan_scope_block_route.py` (and its `ci.yml` entry) is removed in the same PR.
- **Owner:** @shubhodeep1

### `tools/runner_scaler/` (the `runner_scaler` service, `tools/runner_scaler/app.yaml`, `tools/runner_scaler/bootstrap/runner-boot.sh`)

- **Introduced in:** PR for Phase 2 of `docs/plans/digitalocean-runners-for-consumer-pipelines-plan.md` (2026-11-18), Refs #9722
- **Type:** supervisor
- **Removal trigger:** when no repository has set `PIPELINE_RUNS_ON=do-runner` for 30 days; otherwise permanent — review annually.
- **Removal preflight checks:**
  - For every repository in the app's `RUNNER_SCALER_REPOS`, `gh api repos/<repo>/actions/variables/PIPELINE_RUNS_ON` returns HTTP 404 (variable unset).
  - `gh api repos/shubhodeep1/coding-workflows/actions/variables/CI_SELF_HOSTED_ENABLED` returns HTTP 404, or a value other than `true` (issue #11421: coding-workflows' final CI no longer routes to `do-runner-ci-*`), and the app's `RUNNER_SCALER_CI_REPO` is empty.
  - `gh api repos/shubhodeep1/coding-workflows/actions/variables/REVIEW_AGENT_SELF_HOSTED_ENABLED` returns HTTP 404, or a value other than `true`: the review agent's `codex-agent` route to `do-runner-ci-*` does not depend on `CI_SELF_HOSTED_ENABLED`, and the review sweep backstop covers final CI only. `CI_QUICK_SELF_HOSTED_ENABLED` needs no check of its own, because its route also requires `CI_SELF_HOSTED_ENABLED=true`.
  - `curl -sS -H "Authorization: Bearer ${DIGITALOCEAN_ACCESS_TOKEN}" "https://api.digitalocean.com/v2/droplets?tag_name=gh-runner&per_page=1"` reports `meta.total` `0`.
  - The Actions jobs of those repositories over the last 30 days include no job with the label `do-runner` (jobs API, `labels` field).
  - The App Platform app and the Uptime check recorded in the agents file's `## DigitalOcean resources` table are deleted in the same change (ask-first, CLAUDE.md §22.B), and their rows are removed.
  - `tests/test_runner_scaler_*.py` and `tests/runner_scaler_fakes.py` are removed in the same PR.
- **Owner:** @shubhodeep1

### `scripts/plan_autopilot.py` (the `plan_autopilot` job of `.github/workflows/orchestrate_poll.yml`)

- **Introduced in:** PR for #10091 (2026-11-25)
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the only unattended path from `/audit-plans` to a started orchestrator project; the poller runs it behind `PLAN_AUTOPILOT_ENABLED` (default `false`).
- **Removal preflight checks:**
  - `grep -rn plan_autopilot .github/workflows` returns no caller (remove the `plan_autopilot` job and the poll job's `plan_autopilot_*` outputs and steps first).
  - For every repository in `.github/ai/consumer_repos.json` and this one, `gh api repos/<repo>/actions/variables/PLAN_AUTOPILOT_ENABLED` returns HTTP 404 or a value other than `true`.
  - `gh api 'repos/shubhodeep1/coding-workflows/pulls?state=open&per_page=100' --jq '[.[] | select((.head.ref | startswith("ai/plan-autopilot-")) and .head.repo.full_name == "shubhodeep1/coding-workflows")] | length'` prints `0` (no maintenance PR is still open).
  - `tests/test_plan_autopilot.py`, `tests/test_plan_autopilot_workflow_contract.py`, `tests/test_plan_audit_prompt_contract.py` (and their `ci.yml` step), `prompts/mode-plan-audit.txt`, its template and render contract, and the `PLAN_AUDIT` role are removed in the same PR.
- **Owner:** @shubhodeep1

### `tools/telegram-reader/` (entry point `tools/telegram-reader/telegram_reader_main.py`, spec `tools/telegram-reader/app.yaml`, the `/reader/*` routes of `tools/alert-relay`)

- **Introduced in:** PR for #11431 (2026-12-17), Refs #11318
- **Type:** supervisor
- **Removal trigger:** permanent — review annually. It is the only way to see alerts that never passed through the alert relay; remove it only when the relay provably sees every alert.
- **Removal preflight checks:**
  - A clone of `shubhodeep1/alert-inbox` has no record with `"seen_by": "reader"` and a `captured_at` in the last 30 days (`git clone` the inbox, then `grep -rl '"seen_by": "reader"' inbox/` restricted to the last 30 days of `inbox/<YYYY>/<MM>/<DD>/` folders prints nothing). Exception: `seen_by: "reader"` records written right after the reader resumed from a gap longer than the relay's dedup retention (`READER_DEDUP_RETENTION_HOURS`, default 72) are expected false misses; check each against a relay record with the same bot and message text before counting it.
  - `wrangler tail alert-relay` (or the Worker's real-time logs) shows no `ALERT_RELAY outcome=reader_only` line over the last 30 days of reader operation.
  - Every alert sender is routed through the relay and every alert bot is a key of the `ALERT_CAPTURE_ALLOWLIST` Worker secret.
  - The removal PR also deletes the `telegram-reader` DigitalOcean app (ask-first, CLAUDE.md §22.B), the `ALERT_READER_TOKEN` Worker secret, the `/reader/*` routes and `tests/test_telegram_reader.py`; the owner revokes the session in Telegram (Settings -> Devices).
- **Owner:** @shubhodeep1

### `.github/workflows/operator-step-done.yml` (runs `scripts/operator_step_issue.py done-batch`)

- **Introduced in:** PR for #11772 (2026-12-26), Refs #11183
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the only path that ticks a named operator-step entry the pipeline posted with a signed job-token comment, for a caller (the daily activation audit) that has no `AI_COMMENT_SIGNING_SECRET`.
- **Removal preflight checks:**
  - `gh workflow view operator-step-done.yml -R shubhodeep1/coding-workflows` shows only the `workflow_dispatch` trigger (no schedule or event was added that a removal would silently drop).
  - `gh run list -R shubhodeep1/coding-workflows --workflow operator-step-done.yml --limit 20 --json createdAt` lists no run created in the last 30 days, meaning the activation audit no longer dispatches it.
  - The daily activation audit's prompt and scripts no longer name `operator-step-done.yml` (`grep -rn operator-step-done` over the audit's sources prints nothing).
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_operator_step_issue.py` exits 0 after the `done-batch` subcommand and its tests are removed in the same PR.
- **Owner:** @shubhodeep1

### `scripts/gh_app_read_token.sh`

- **Introduced in:** PR for #12455 (2026-12-29), Refs #12405
- **Type:** long-running
- **Removal trigger:** permanent — review annually. It is the only job-side path to the read-only GitHub App token (`docs/plans/github-app-read-allowance-plan.md` Phase 1 step 4); workflow steps run `fetch`/`cleanup` and `gh_read` runs `refresh`, behind `GH_APP_READ_ENABLED` (default `false`).
- **Removal preflight checks:**
  - `git grep -n gh_app_read_token.sh -- .github workflow-templates scripts` returns nothing (no workflow step, template or `gh_read` caller is left).
  - `tests/test_gh_app_read_token.py` and the `docs/INVENTORY.md` line are removed in the same PR.
- **Owner:** @shubhodeep1
