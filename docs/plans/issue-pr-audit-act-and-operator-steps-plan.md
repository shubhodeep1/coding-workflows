# Daily issue/PR audit: act on blocked items, and make human steps operator steps by default

## Summary

The daily issue/PR audit (#10153) finds and diagnoses blocked items but never acts on them, and its fix plans wait in a one-document-per-cycle queue. This plan adds an act stage to the same daily job: it files one issue per fix plan, holds each stalled item on its fix and hands it back to the unblock judge when the fix merges, and records real human steps in the `ai:operator-step` tracker. It also changes the five places where a human step still stalls work, so the step is recorded as an operator step and the item continues with the new code switched off.

## Automation wiring (§18.E)

| Question | Answer |
|---|---|
| New script / extended script / code-only? | Three new scripts: `scripts/issue_pr_audit_act.py` (Phase 3), `scripts/issue_pr_audit_items.py` (Phase 4), `scripts/setup_required_operator_step.sh` (Phase 5b). One new prompt: `prompts/mode-issue-pr-audit-private.txt` (Phase 6). Everything else extends existing scripts, workflows and prompts. |
| Scheduler / PR-push entry points | The existing `collect-logs` job of `.github/workflows/workflow-log-analysis.yml`, `0 6 * * *` schedule (or a `workflow_dispatch` with `issue_pr_audit=true`): three new steps, each one `bash scripts/issue_pr_audit_run.sh <subcommand>`. Phase 4's scan and ledger change runs in the existing poller unblock scan (`.github/workflows/orchestrate_poll.yml` → `run_unblock_scan`) and `.github/workflows/unblock_judge.yml`. Phase 5 changes run inside the existing `plan.yml`, `implement.yml`, `review_autofix.yml`, `orchestrate_clarify_respond.yml` and `unblock_judge.yml` runs. Phase 5c's tick rule runs in the existing daily `scripts/operator_step_daily_tick.sh` step. |
| New long-running supervisor (§18.C)? | No. Everything rides existing crons. |
| DB work (§18.D)? | None. No MongoDB collection, index or contract is touched (§10 N/A). |
| `docs/scripts-pending-removal.md` (§18.F) | No entry. None of the new scripts is single-use, long-running or a supervisor: each runs once per daily audit or per phase run, permanently. |
| Jobs per triggering event (§33) | 06:00 UTC schedule: 1 job before (`collect-logs`), 1 job after. No job, workflow or matrix leg is added anywhere. |

## Context

### What exists

- **Daily issue/PR audit (#10153).** Steps at the end of `collect-logs` in `workflow-log-analysis.yml`; bodies in `scripts/issue_pr_audit_run.sh` (`collect`, `scrub-credentials`, `analyze`, `deliver`, `telegram`) and `scripts/issue_pr_audit.py`. It reads every repository the pipeline account reaches (100 on 2026-11-30), finds blocked items with tier-1 rules (`blocked_latch`, `scripts/issue_pr_audit.py:769`), has the `ISSUE_PR_AUDIT` model role write a report with `AUD-###` fix plans (`prompts/mode-issue-pr-audit.txt`), delivers it as `analysis/issue-pr-audit-<date>.md` through a report PR, and sends one Telegram message per UTC day. The model step holds no `GH_PAT`.
- **Fix-plan hand-off.** `scripts/apply_analysis_on_main.sh:161` adds `analysis/issue-pr-audit-*.md` to the promote-cycle queue (`APPLY_ANALYSIS_DOC_GLOB_EXTRA`), one document per cycle, skipped while a project is in flight.
- **Unblock judge.** `scripts/unblock_scan.py` picks blocked items, `scripts/unblock_judge.sh` / `scripts/unblock_actions.py` / `scripts/unblock_ledger.py` judge and act, at most `UNBLOCK_MAX_ROUNDS_PER_ITEM` (3) rounds. A terminal verdict parks the item in the needs-human digest (`scripts/operator_step_issue.py needs-human park`) with `ai:needs-human`.
- **Operator-step tracker.** `scripts/operator_step_issue.py upsert|tick|resolve`: one "Operator steps waiting" issue per repository, one entry comment per key, ticked by the poller (`resolve`), the promote cycle (`tick`) and the daily observable tick (`scripts/operator_step_daily_tick.sh`).
- **Upstream reporting.** `scripts/workflow_failure_heal_report.sh` already reports a consumer item that gets a human-needed label to this repository's heal intake.

### What is wrong (evidence)

1. **Nothing acts on a blocked item.** The 2026-11-30 report (`analysis/issue-pr-audit-2026-11-30.md`) lists 74 known blocked items. The audit prompt is read-only by contract, and a parked item is skipped by the unblock scan for as long as the digest lists it (`scripts/unblock_scan.py`, skip reason `parked`). Nothing re-dispatches when `ai:needs-human` is removed. A parked item waits for a person indefinitely.
2. **60 of those 74 are false alarms.** Operator-step trackers, retro trackers, the security-audit tracker and `ai:auto-heal-source` items parked while an upstream heal runs are flagged as `stalled_pipeline:<label>`. The 2026-11-29 report planned the fix as AUD-008; it has not been handed off.
3. **Fix plans do not reach the pipeline.** Two reports hold 17 `AUD-###` plans. None has been dispatched: the queue takes one document per promote cycle and project #10290 (a `workflow-optimization` document) is in flight.
4. **The audit cannot diagnose consumer items.** All 7 repositories in `.github/ai/consumer_repos.json` are private and this repository is public, so decision D7 of #10153 redacts their items to `private:<hash>#<n>` with no text. The report says "metadata only, cause not visible" for every consumer item.
5. **Human steps still stall work.** An inventory of every stop site (about 45) shows four groups:

| Group | Sites | Today |
|---|---|---|
| The pipeline gave up (retry, round or budget cap) | about 35, most in `scripts/orchestrate_poll_process.sh`, plus `scripts/review_sweep_round_cap.sh:211`, `scripts/review_rb_judge.sh:2297`, `scripts/workflow_failure_heal_intake.sh:1885-1945`, `scripts/unblock_judge.sh:1926-1957` | Judge rounds, then parked with `ai:needs-human`. |
| A real operator action (secret, variable, setting, manual merge) | 5, listed below | Inconsistent: some park, some continue without recording the step. |
| A safety gate (scope, destructive change, protected path) | `scripts/implement_handle_guard_block.sh:288-307` and `:419-443`, `scripts/implement_heal_preflight.sh:48`, the automation-path plan hold (`plan.yml:3602`, `scripts/orchestrate_poll_process.sh:23420`) | Waits for a maintainer by design, with a comment and a CRITICAL page but no operator step. |
| A product decision | clarify / plan `BLOCKED:` on auth-walled input, the responder's `ESCALATE` (`scripts/orchestrate_parse_and_post_answer.sh:150-215`), the stall judge's `escalate_human` with a justification | Out of scope (Q8). |

The five operator-action sites:

| # | Site | Today |
|---|---|---|
| S1 | Unblock judge `operator_step` verdict with an `_UNSET_OPERATOR_STEP` placeholder: `scripts/unblock_actions.py:1734-1751`, `scripts/unblock_judge.sh:3024-3099` | Writes the tracker entry, then after the fix-up merges holds the item (`hold=placeholder_retired`) until a repository variable or secret of that name exists, or posts `escalated=operator_step` and never resumes it. |
| S2 | Plan and implement `BLOCKED:` for a private credential: `prompts/mode-plan.txt:125-135`, `plan.yml:2598-2800` (label at `:2705`), `prompts/mode-implement.txt:209-217`, `implement.yml:6286-6330` (label at `:6314`) | `ai:blocked`, "human input required", CRITICAL or WARNING page. No operator step. |
| S3 | Clarify responder placeholder rule: `prompts/mode-clarify-respond.txt:92-106`, `scripts/auto_decisions.py:213-322` | The item continues, but the step is only a `SETUP-<n>` line in the auto-decision record. Nothing reaches the tracker. |
| S4 | Review-blocked judge approved, `ENABLE_AUTO_MERGE` is false: `scripts/review_autofix_step_post_review_blocked_comment.sh` (`auto_merge_disabled`) | Comment "Please merge this PR manually". No operator step. |
| S5 | Final merge refused after `MAX_FINAL_MERGE_ATTEMPTS`: `scripts/orchestrate_poll_process.sh:20339`, `:20353` | `ai:blocked`, CRITICAL page. No operator step. |

### Mechanics this plan relies on (verified in this checkout)

- `scripts/dependency_wait_resume.py` cannot be the hold: it scans issues only, `issue=` targets must be in the item's own repository, and resume restarts only clarify or plan (`PARK_PHASES`, `:120`).
- Unblock markers and operator-step entries are trusted only when authored by the pipeline login (the `GH_PAT` user). A comment posted through the signing shim is authored by `github-actions[bot]`, so the new scripts post with the PAT directly.
- `operator_step_issue.py upsert --repo <any repo the token can write>` works across repositories. Keys match `^[a-z0-9][a-z0-9-]{0,63}$`. Only `pr-<n>` and `project-<n>` keys are auto-ticked by `resolve`.
- An issue opened by the PAT user starts clarify on `issues.opened` unless it carries an excluded label (`clarify.yml:36-45`). `ai:engine-claude` selects the Claude engine.
- A consumer's pipeline code comes from its pinned `@stable` commit. `scripts/orchestrate_poll_process.sh:19782-19800` already compares a consumer's pin commit date with an upstream issue's close time before resuming.

## Decisions

### D1 — Run inside the existing daily audit (Q1 A)
- **Chosen:** new steps in the `collect-logs` job of `workflow-log-analysis.yml`.
- **Alternatives considered:** a Claude Code scheduled cloud session.
- **Why:** the audit already scans every repository there with `GH_PAT`. A cloud session reaches only attached repositories, has no GraphQL, and session-based automation was retired on 2026-10-03.

### D2 — The model stays read-only (Q2 A)
- **Chosen:** the model writes a JSON action list. Deterministic scripts holding `GH_PAT` validate each action against an allowlist and execute it.
- **Alternatives considered:** a write-capable model step.
- **Why:** it keeps the audit's rule that the model step holds no secret, and every write is testable offline.

### D3 — Where fix issues go (Q3 A)
- **Chosen:** defects in code this repository ships (including `workflow-templates/`) get an issue here. Defects in a consumer's own configuration or application code get an issue in that consumer. Every issue carries `ai:audit-fix` and `ai:engine-claude`, uses `Refs` links only (§19), and is deduplicated by a body marker.
- **Alternatives considered:** always file here.
- **Why:** the audit prompt already draws this line, and a consumer's pipeline can only change its own repository.

### D4 — Act only where the pipeline runs (Q5 A)
- **Chosen:** the act scope is this repository plus `.github/ai/consumer_repos.json`. Every other repository stays diagnose-only.
- **Alternatives considered:** every repository the account reaches.
- **Why:** an item in a repository without the pipeline has nothing to resume it.

### D5 — Hold on the fix, resume when it merges (Q6 A, Q10 A, Q13 A)
- **Chosen:** the executor posts an `ai:audit-hold:v1` marker on the stalled item naming its fix issue. The daily run evaluates open holds. When the fix is merged (and, for a consumer item waiting on a fix here, when the consumer's pin carries it), the executor marks the hold `done`, and the unblock scan and ledger then treat the item as new: fresh rounds, at most 2 such cycles per item. The item is never closed and never retried before the fix lands.
- **Alternatives considered:** extending dependency waits to PRs and later phases; adding a hold kind the unblock judge evaluates itself.
- **Why:** dependency waits cannot hold a PR or a later phase. A hold the judge evaluates would cost one judge workflow run per held item every `--marker-hours` (6); evaluating in the daily job costs no extra run (§33). The judge still owns the resume, so the resume command per stop is its existing, tested logic.

### D6 — Real human steps become operator steps and the item continues (Q7 A, Q12 A)
- **Chosen:** for a secret, variable, setting, external account, billing or cloud change: write the step to the repository's `ai:operator-step` tracker, let the item continue with the code that needs it switched off behind a placeholder, and file one issue so the stage that parked it does this itself next time. S1 to S5 are changed to do so at the source. An item that hits the same stop again stays parked and is alerted.
- **Alternatives considered:** record the step but keep the item parked until it is done.
- **Why:** the step is only needed at activation (`/deploy-activate`), not to merge the code.

### D7 — Safety gates stay gates (Q11 A)
- **Chosen:** scope, destructive-change and protected-path stops keep waiting for a maintainer. The approval is listed as an operator step with the exact command, and in the Telegram message. Amended by the owner on 2026-12-06 (#10735): when the pipeline's own recorded clarify decision already allowed a file, the plan step adds those paths to `files_touched` itself and approves. Every other out-of-list path still waits for a person.
- **Alternatives considered:** auto-approve after a number of days.
- **Why:** auto-approval is the unsafe option (§1).

### D8 — Product decisions are out of scope (Q8 A)
- **Chosen:** items blocked on a product decision stay with clarify, the unblock judge and the needs-human digest. The report and the Telegram message list them.
- **Alternatives considered:** auto-answer with the recommended option and record it as reversible.
- **Why:** a product decision is not an operator action.

### D9 — One Telegram message (Q8 add-on, Q14 A)
- **Chosen:** a "Needs your action" section at the top of the existing daily audit message, also sent on a day when that section is the only content.
- **Alternatives considered:** a separate WARNING alert per operator step.
- **Why:** two daily messages would compete.

### D10 — Default on, capped (Q9 A)
- **Chosen:** `ISSUE_PR_AUDIT_ACT_ENABLED` defaults to `true`. Each run files at most 10 issues and changes at most 10 items.
- **Alternatives considered:** a dry run until a variable is set.
- **Why:** the repository's convention is default-on `_ENABLED` switches, and a variable a person must set is itself a human step.

### D11 — Private consumers get a second, private model pass (Q17 A)
- **Chosen:** a second model call reads the full text of consumer items and writes only an action list, which is never committed, uploaded or logged. Consumer-detail issues are opened in the private consumer. Text bound for this public repository names the source as `private:<hash>#<n>` and is rejected by the script if it contains a private repository name or item title.
- **Alternatives considered:** rules only for consumers; running the diagnosis inside each consumer.
- **Why:** rules alone give no root cause, and a per-consumer run costs 7 more model runs a day and a template change in every consumer.

### D12 — Direct issues replace the queue for audit reports (Q18 A)
- **Chosen:** the act stage files one issue per fix plan, oldest unfiled first. `APPLY_ANALYSIS_DOC_GLOB_EXTRA` defaults to `none`. `workflow-optimization` documents stay in the queue.
- **Alternatives considered:** direct issues only for plans a blocked item waits on.
- **Why:** two hand-off paths for the same plan would file it twice.

### D13 — Plan PR branch (Q16 A)
- **Chosen:** the plan PR is opened from the session branch `claude/modest-lamport-gcij0e`.
- **Alternatives considered:** `claude/write-plan-<slug>`.
- **Why:** the session may push only to its own branch.

## Goals

- A tracker, retro, security-audit, consumer-health, provider-outage, heal-intake-queue, scheduled-validation or `ai:auto-heal-source` item is never reported as blocked.
- Every fix plan in an audit report becomes one issue labelled `ai:audit-fix` and `ai:engine-claude` within `ceil(plans / 10)` daily runs, and no plan is ever filed twice.
- Every actionable blocked item in the act scope gets exactly one of: a hold on a named fix issue, an operator step, an approval step, or a `report_only` line with a category.
- A held item is handed back to the unblock judge within one daily run of its fix merging (plus the consumer's pin update for a fix in this repository), with a fresh set of judge rounds, at most 2 cycles per item.
- No private repository name or private item title is written to this repository's issues, comments, committed files, artifacts or job log.
- After Phase 5, none of S1 to S5 leaves an item parked without an `ai:operator-step` entry, and S1 to S3 let the item continue.
- The daily Telegram message has a "Needs your action" section whenever a person has something to do, and no second message is sent.
- The 06:00 event still runs one job.

## Non-goals

- Auto-answering product decisions (D8).
- Auto-approving safety gates (D7), except the scope stop for files a recorded clarify decision already allowed (D7 as amended, #10735).
- Acting in repositories outside the act scope (D4).
- Closing obsolete or duplicate items (Q6 C was not chosen).
- Removing any give-up site. They stay as the bounded-retry backstop; the act stage is what follows a park.
- Cancelling or reporting wedged queued runs (§33.D).
- The `workflow-optimization` document stream and its queue.
- An issue-dedup gate for every pipeline issue (`docs/plans/issue-dedup-gate-plan.md`).

## Constraints

- **§1 security.** Issue and PR text is untrusted. Model-written text is copied into issues and comments only inside a fenced block under a fixed heading, never as a marker, a label or a line that starts with `/`. Markers, labels, keys and commands come from the scripts only. The private pass output never leaves `RUNNER_TEMP`.
- **§6 naming.** No identifier is renamed or removed. `NEVER_BLOCKED_LABEL`, `HARD_BLOCK_LABELS`, `HOLD_KINDS`, every existing marker, log prefix, step `name:` and `id:` stay as they are. New names, checked on 2026-12-01 with zero matches in the repository: `scripts/issue_pr_audit_act.py`, `scripts/issue_pr_audit_items.py`, `scripts/setup_required_operator_step.sh`, `prompts/mode-issue-pr-audit-private.txt`, label `ai:audit-fix`, markers `ai:audit-fix:v1` and `ai:audit-hold:v1`, variables `ISSUE_PR_AUDIT_ACT_ENABLED`, `ISSUE_PR_AUDIT_ACT_MAX_ISSUES`, `ISSUE_PR_AUDIT_ACT_MAX_UNSTICKS`, `ISSUE_PR_AUDIT_ACT_MAX_CYCLES`, `ISSUE_PR_AUDIT_HOLD_MAX_DAYS`, `ISSUE_PR_AUDIT_TRACKER_LABELS`, `ISSUE_PR_AUDIT_PRIVATE_PASS_ENABLED`, `ISSUE_PR_AUDIT_PRIVATE_TIMEOUT_MINUTES`, `ISSUE_PR_AUDIT_PRIVATE_MAX_ITEMS`, `UNBLOCK_OPERATOR_STEP_RESUME_ENABLED`, `SETUP_OPERATOR_STEP_ENABLED`, `GATE_OPERATOR_STEP_ENABLED`, log prefixes `ISSUE_PR_AUDIT_ACT`, `ISSUE_PR_AUDIT_HOLD`, `ISSUE_PR_AUDIT_PRIVATE`, `SETUP_OPERATOR_STEP`, `GATE_OPERATOR_STEP`. Each implementer re-runs the collision check before adding a name.
- **§4 env vars.** Every new variable has a default and is read through `${{ vars.NAME || '<default>' }}` in `env:`.
- **§14 consumers.** Phases 4, 5a, 5b and 5c change scripts and prompts that consumers run from `@stable`. They reach the 7 repositories in `.github/ai/consumer_repos.json` on the next release through the existing sync. No template file changes, so no consumer wrapper changes. `ai:audit-fix` is added to `.github/ai/label_contract.v1.json` and reaches consumers through the label sync.
- **§15 API hygiene.** Per daily run the act stage adds: at most 3 pages of one `ai:audit-fix` issue listing in this repository, 1 create call per filed issue (at most 10), 1 read per distinct fix issue an open hold names (at most 20), 1 contents read and 1 commit read per consumer with a met upstream hold (cached per run), and per changed item (at most 10) 1 comment and at most 1 label call, plus the `operator_step_issue.py upsert` calls. Item comments and labels come from the details the collect step already fetched. Each new helper's docstring states its call count and its fail-open behaviour.
- **§27 file size.** `workflow-log-analysis.yml` is 225,284 bytes, `plan.yml` 268,946, `implement.yml` 404,795. Every new step is one `run:` line calling a script. Each implementer checks `wc -c` and keeps `implement.yml` under 480,000.
- **§33 runners.** No new job. `collect-logs` `timeout-minutes` goes from 100 to 130: at most 15 minutes for the private pass, about 10 for the two act steps, 5 headroom. That is under 360.
- **§19.** Scripts write `Refs`, never an auto-close keyword. Before a model-written body is posted, any `close|closes|closed|fix|fixes|fixed|resolve|resolves|resolved` followed by an issue reference is rewritten to `Refs`.
- **§20 / §30.** Each phase PR adds one `changelog.d/` fragment and one `agents.d/` fragment, and updates the README variable tables.

## Approach

The daily audit gets three additions, all steps of `collect-logs`, in this order:

`collect` → `scrub-credentials` → `analyze` → **`analyze-private`** (Phase 6) → **`act-issues`** (Phase 3) → **`act-items`** (Phase 4) → `deliver` → upload → `telegram`

1. **Report** (Phases 1, 2). Tier 1 stops flagging trackers and marks each blocked entry with `act_scope` and `actionable`. The model adds a `## Actions` section: one JSON object per actionable blocked item. `finalize` validates it into `actions.json` and replaces the section with deterministic lines.
2. **File** (Phase 3). `issue_pr_audit_act.py file-issues` reads the `### AUD-###:` plans of today's report and of the committed reports, skips plans already tracked, and files the rest, deduplicated by an `ai:audit-fix:v1` marker.
3. **Hold, record, resume** (Phase 4). `issue_pr_audit_items.py resume` evaluates open holds first; `apply` then executes today's actions.
4. **Private pass** (Phase 6). The same contract for consumer items, in a second model call whose output stays in `RUNNER_TEMP`.
5. **Tell the owner** (Phase 7). The Telegram message gets a "Needs your action" section.

Phase 5 is separate from the audit: it changes S1 to S5 and the safety gates so the pipeline writes operator steps itself. The act stage then only handles what slips through, and the existing backlog.

### Action contract

One object per actionable blocked item:

```json
{"item": "<URL or private:<hash>#<n>, exactly as in the audit data>",
 "kind": "fix_issue | operator_step | approval_step | report_only",
 "category": "pipeline_defect | consumer_defect | operator_action | safety_gate | product_decision | in_progress | not_blocked | outside_pipeline",
 "cause": "AUD-### | <issue URL listed in the audit data> | ''",
 "reason": "<one line, at most 300 characters>",
 "step": {"title": "<at most 120>", "instructions": "<at most 1000>", "placeholder": "<NAME_UNSET_OPERATOR_STEP or ''>"}}
```

Validation (`issue_pr_audit.py`, new function `validate_actions`):

- `item` must be an `actionable` entry of the digest. One action per item; a second is dropped.
- `fix_issue` needs `category` `pipeline_defect` or `consumer_defect` and a `cause` that is an `AUD-###` with a `### AUD-###:` heading in this report, or the URL of an open issue the audit data lists (heal issues, `ai:audit-fix` issues).
- `operator_step` needs `category` `operator_action` and a `step` with a title and instructions. `placeholder`, when set, must end in `_UNSET_OPERATOR_STEP` (the suffix `scripts/unblock_ledger.py` already uses). `cause` may name the `AUD-###` plan that makes the parking stage write the step itself.
- `approval_step` needs `category` `safety_gate`. Its step text comes from the script, never the model.
- `report_only` takes any remaining category.
- Text fields: control characters, `<!--`, `-->` and leading `/` are stripped; over-long fields are cut.
- An invalid entry is dropped and counted. The report stays valid (fail open).

The prompt tells the model: before choosing `operator_step`, check whether a change to this repository's automation could remove the need for the person; if it could, plan it as an `AUD-###` fix and name it in `cause`.

### Markers

- Fix issue, first body line: `<!-- ai:audit-fix:v1 fp=<12 hex> report=<YYYY-MM-DD> aud=<AUD-###> -->`. `fp` is `title_hash(normalize_title(<plan title>))` (`scripts/issue_pr_audit.py:630-636`).
- Hold, last line of the hold comment on the item: `<!-- ai:audit-hold:v1 item=<n> fix=<owner>/<repo>#<m> cycle=<k> -->`. Ended with `state=done` or `state=expired` appended before ` -->`, in a new comment. For an operator step the `fix=` value is `operator-step` and the marker is written with `state=done` at once.
- Both are trusted only when the comment author is the pipeline login.

## Phases & Merge Strategy

Each phase is one PR, production-safe at merge, and mergeable in any order. Where a phase reads a file another phase writes, a missing file is a logged no-op. A helper that another merged phase already added to `scripts/issue_pr_audit.py` is reused, not duplicated.

1. **Phase 1: tier 1 stops flagging trackers and parking labels.**
   - **Files:** `scripts/issue_pr_audit.py`, `tests/test_issue_pr_audit.py`, `.github/workflows/workflow-log-analysis.yml` (one `env:` line), `README.md`, `agents.d/`, `changelog.d/`.
   - **Done when:** a fixture item labelled `ai:operator-step`, `ai:retro`, `ai:security-audit` (with or without `ai:needs-human`), `ai:auto-heal-source`, `ai:consumer-health`, `ai:provider-outage`, `ai:heal-intake-queue` or `ai:scheduled-validation-failed` yields `blocked_latch == ""`, and an `ai:needs-human` issue without those labels is still `label:ai:needs-human`.
   - **Rollback:** revert, or set `ISSUE_PR_AUDIT_TRACKER_LABELS` to `none`.
2. **Phase 2: action contract in the report.**
   - **Files:** `prompts/mode-issue-pr-audit.txt`, `prompts/_templates/mode-issue-pr-audit.txt`, `scripts/issue_pr_audit.py`, `scripts/check_issue_pr_audit_report.py`, `scripts/issue_pr_audit_run.sh`, their tests, `README.md`, `agents.d/`, `changelog.d/`.
   - **Done when:** a fixture model output with a valid `## Actions` block produces `actions.json` and a report whose `## Actions` section holds one deterministic line per action; an output without the section, or with broken JSON, still passes the report check and logs `ISSUE_PR_AUDIT_ACTIONS outcome=missing|partial`. Nothing executes actions in this phase.
   - **Rollback:** revert. Reports written meanwhile stay valid: the checker accepts the section as optional.
3. **Phase 3: file fix issues, and take audit reports out of the queue.**
   - **Files:** `scripts/issue_pr_audit_act.py` [new], `tests/test_issue_pr_audit_act.py` [new], `scripts/issue_pr_audit_run.sh`, `scripts/issue_pr_audit.py` (state and purge), `.github/workflows/workflow-log-analysis.yml`, `.github/ai/label_contract.v1.json`, `scripts/apply_analysis_on_main.sh`, `tests/test_apply_analysis_on_main.py`, `tests/test_workflow_issue_pr_audit_wiring.py`, `README.md`, `agents.d/`, `changelog.d/`.
   - **Done when:** against a fake `gh`, two reports with 12 untracked plans file 10 issues in one run and 2 in the next, oldest report first; a second run over the same reports files none; a plan whose **Existing tracking** holds an issue or PR URL is skipped; `ISSUE_PR_AUDIT_ACT_ENABLED=false` makes no API call; `APPLY_ANALYSIS_LIST_ONLY` no longer lists audit reports by default.
   - **Rollback:** set `ISSUE_PR_AUDIT_ACT_ENABLED=false` and `APPLY_ANALYSIS_DOC_GLOB_EXTRA=analysis/issue-pr-audit-*.md` in the step environment, or revert. Issues already filed stay; they carry the marker, so a re-enable does not file them again.
4. **Phase 4: holds, operator and approval steps, resume.**
   - **Files:** `scripts/issue_pr_audit_items.py` [new], `tests/test_issue_pr_audit_items.py` [new], `scripts/issue_pr_audit_run.sh`, `scripts/issue_pr_audit.py`, `.github/workflows/workflow-log-analysis.yml`, `scripts/unblock_scan.py`, `scripts/unblock_ledger.py`, `tests/test_unblock_judge.py` (and the scan / ledger test files that exist), `tests/test_workflow_issue_pr_audit_wiring.py`, `README.md`, `agents.d/`, `changelog.d/`.
   - **Done when:** the tests under "Tests → Phase 4" pass. Without `actions.json` the step logs `ISSUE_PR_AUDIT_ACT outcome=skipped reason=no_actions` and still evaluates open holds.
   - **Rollback:** `ISSUE_PR_AUDIT_ACT_ENABLED=false` stops new holds and resumes. Reverting the scan and ledger change makes `ai:audit-hold:v1` markers inert: items return to their parked state.
5. **Phase 5a: the unblock judge resumes an item after an `_UNSET_OPERATOR_STEP` fix-up (S1).**
   - **Files:** `scripts/unblock_judge.sh`, `scripts/unblock_actions.py`, `scripts/unblock_ledger.py`, `prompts/mode-judge-unblock.txt`, `prompts/_templates/mode-judge-unblock.txt`, `tests/test_unblock_judge.py`, `README.md`, `agents.d/`, `changelog.d/`.
   - **Done when:** with the flag on, a merged `_UNSET_OPERATOR_STEP` fix-up leads to the stop's resume command and no `placeholder_retired` hold; an existing unmet `placeholder_retired` hold whose fix-up is merged ends as `outcome=resumed_dark`; with the flag `false` both behave as today.
   - **Rollback:** `UNBLOCK_OPERATOR_STEP_RESUME_ENABLED=false`, or revert.
6. **Phase 5b: setup steps reach the tracker, and plan / implement stop blocking on run-time credentials (S2, S3).**
   - **Files:** `scripts/setup_required_operator_step.sh` [new], `tests/test_setup_required_operator_step.py` [new], `prompts/mode-plan.txt`, `prompts/_templates/mode-plan.txt`, `prompts/mode-implement.txt`, `prompts/_templates/mode-implement.txt`, `.github/workflows/plan.yml`, `.github/workflows/implement.yml`, `scripts/orchestrate_parse_and_post_answer.sh`, `scripts/stage_support_for_phase.sh`, prompt-contract tests (`tests/test_plan_clarify_blocked_output.py` and the implement equivalent), `README.md`, `agents.d/`, `changelog.d/`.
   - **Done when:** a fixture output with a `SETUP REQUIRED:` block upserts one `setup-<issue>` entry and exits 0; output without the block makes no API call; a failing upsert exits 0 with a `::warning`; the prompt tests assert the new wording in all four prompt files.
   - **Rollback:** `SETUP_OPERATOR_STEP_ENABLED=false` stops the tracker writes. Reverting the prompts returns plan and implement to `BLOCKED:` on credentials.
7. **Phase 5c: gates and manual-merge stops write operator steps, and the daily tick closes them (S4, S5, safety gates).**
   - **Files:** `scripts/implement_handle_guard_block.sh`, `scripts/review_autofix_step_post_review_blocked_comment.sh`, `scripts/orchestrate_poll_process.sh`, `.github/workflows/plan.yml` or the script its automation-path hold step calls, `scripts/operator_step_issue.py`, `scripts/stage_support_for_phase.sh`, `tests/test_operator_step_issue.py`, the guard-block and review-blocked comment tests, `README.md`, `agents.d/`, `changelog.d/`.
   - **Done when:** each of the five sites upserts its entry once (a second run with the same content is a no-op) and never fails its caller; `tick --observable` ticks an `approve-<n>` or `merge-<n>` entry whose item is closed or has lost its gate labels, and leaves one whose item is unchanged.
   - **Rollback:** `GATE_OPERATOR_STEP_ENABLED=false`, or revert. Entries already written are ticked by hand or by the tick rule.
8. **Phase 6: private pass for consumer items.**
   - **Files:** `prompts/mode-issue-pr-audit-private.txt` [new], `prompts/_templates/mode-issue-pr-audit-private.txt` [new], `scripts/issue_pr_audit.py`, `scripts/issue_pr_audit_run.sh`, `.github/workflows/workflow-log-analysis.yml`, `tests/test_issue_pr_audit.py`, `tests/test_workflow_issue_pr_audit_wiring.py`, `README.md`, `agents.d/`, `changelog.d/`.
   - **Done when:** the leak tests under "Tests → Phase 6" pass; with no actionable private item the model is not called; the step holds no `GH_PAT`, Telegram or signing secret; `actions-private.json` is in no upload path and no commit path.
   - **Rollback:** `ISSUE_PR_AUDIT_PRIVATE_PASS_ENABLED=false`, or revert. Consumer items return to metadata-only.
9. **Phase 7: "Needs your action" in the daily Telegram message.**
   - **Files:** `scripts/issue_pr_audit.py` (`telegram_decision`, `render_telegram`), `scripts/issue_pr_audit_run.sh` (`ipa_telegram`), `tests/test_issue_pr_audit.py`, `README.md`, `agents.d/`, `changelog.d/`.
   - **Done when:** with act result files present the message starts with the section; with none it is byte-identical to today's; a day with no blocked items but a non-empty section sends; a second run the same UTC day does not.
   - **Rollback:** revert.

## Implementation Steps

### Phase 1: tier 1 stops flagging trackers and parking labels

1. `scripts/issue_pr_audit.py`: add a constant `TRACKER_PARKING_LABELS` with `ai:operator-step`, `ai:retro`, `ai:security-audit`, `ai:auto-heal-source`, `ai:consumer-health`, `ai:provider-outage`, `ai:heal-intake-queue`, `ai:scheduled-validation-failed`. In `load_settings` (`:167`) read `ISSUE_PR_AUDIT_TRACKER_LABELS` (comma or space separated; empty means the constant; `none` means no label) into `settings["tracker_labels"]`.
2. `blocked_latch` (`:769`): after the `NEVER_BLOCKED_LABEL` check and before the `HARD_BLOCK_LABELS` check, return `""` when the item carries any label in `settings["tracker_labels"]`. `NEVER_BLOCKED_LABEL` and `HARD_BLOCK_LABELS` are unchanged (§6).
3. `classify` (`:1122`): count the items skipped this way per repository and add `trackers=<n>` to the `ISSUE_PR_AUDIT_REPO` log line. A previously "known" blocked entry that is now a tracker is dropped from the next state without a report line.
4. `.github/workflows/workflow-log-analysis.yml`, step `issue_pr_audit_collect`: add `ISSUE_PR_AUDIT_TRACKER_LABELS: ${{ vars.ISSUE_PR_AUDIT_TRACKER_LABELS || '' }}`.
5. Tests, README row, `agents.d/` and `changelog.d/` fragments (`fixed`).

### Phase 2: action contract in the report

1. `scripts/issue_pr_audit.py`: add `act_scope_repos(checkout, host)`, which returns the host plus the entries of `.github/ai/consumer_repos.json` (missing or invalid file: the host alone, logged). In `_digest_item` (`:1285`) set on each blocked entry `act_scope` and `actionable`. `actionable` is true when `act_scope` is true, and the item carries `ai:needs-human` or has no trusted `ai:unblock:v1` or `ai:unblock-wait:v1` marker comment newer than 24 hours, and its newest trusted `ai:audit-hold:v1` marker (if any) carries a `state=`. All three come from the comments the collect step already fetched; no new call.
2. `render_model_input` (`:1364`): replace the "Known blocked items (list with their age; no new diagnosis needed)" heading for actionable known items with a section "Actionable blocked items (one action each)" that renders them like new blocked items. Non-actionable known items keep the existing section. Actionable entries get the input budget right after new blocked items.
3. `prompts/mode-issue-pr-audit.txt` and its `_templates` copy: add heading 9, `## Actions`, with the contract of "Approach → Action contract", the pipeline-change check before `operator_step`, and the rule that the section holds exactly one fenced `json` array. The read-only scope constraints stay.
4. `finalize_report` (`:1454`): extract the first fenced `json` block under `## Actions`, run the new `validate_actions(actions, digest, report_text)`, write `actions.json` to the workdir, replace the section body with one line per valid action (`- <item> — <kind> — <category> — <cause or none> — <reason>`), or `none`. Add `actions=<n> actions_dropped=<n>` to the Metrics Appendix and log `ISSUE_PR_AUDIT_ACTIONS outcome=valid|partial|missing count=<n> dropped=<n>`.
5. `scripts/check_issue_pr_audit_report.py`: accept `## Actions` as an optional heading between `## Clean Items` and `## Metrics Appendix`. A report without it stays valid. The `--errors-out` vocabulary gains `actions_missing` so the one retry asks for the section.
6. `scripts/issue_pr_audit_run.sh` `ipa_analyze` (`:150`): pass the workdir path for `actions.json`; no secret is added.
7. Tests, README "Issue/PR audit" section, fragments (`added`).

### Phase 3: file fix issues, and take audit reports out of the queue

1. `scripts/issue_pr_audit_act.py` [new], stdlib only, `gh api` transport copied in shape from `GhTransport` (`scripts/issue_pr_audit.py:248`). Subcommand `file-issues --workdir --checkout --host --run-url`:
   - Parse every `### AUD-###: <title>` section of today's report in the workdir and of `analysis/issue-pr-audit-*.md` in the checkout, oldest report date first.
   - Skip a plan whose **Existing tracking** field holds a `https://github.com/<owner>/<repo>/(issues|pull)/<n>` URL.
   - List `repos/<host>/issues?labels=ai:audit-fix&state=all&per_page=100` (at most 3 pages) and collect `fp` values from first body lines whose author is the pipeline login. Skip a plan whose `fp` is in the set.
   - File the rest, at most `ISSUE_PR_AUDIT_ACT_MAX_ISSUES` (default 10, range 0-50): title `Audit fix: <plan title>` (cut at 200 characters); labels `ai:audit-fix`, `ai:engine-claude`; body = the marker line, one fixed sentence saying the plan is a recommendation of the daily audit to re-validate against the current repository, the run URL, the plan's fields inside a fenced block, and `Refs` lines for the public item URLs the plan's **Evidence** names. Apply the §19 rewrite to the model text.
   - After a failed create, re-read the listing once; never retry the create in the same run.
   - Write `act-issues.json` (`{"<report>|<AUD>": {"number", "url", "fp"}}` for filed and already-present issues, and `complete_reports`: the reports whose every plan is filed or tracked).
   - Log `ISSUE_PR_AUDIT_ACT op=file_issue aud= fp= outcome=filed|exists|tracked|capped|failed` per plan and one `ISSUE_PR_AUDIT_ACT op=file_issues filed= exists= tracked= capped= failed=` summary.
   - Disabled (`ISSUE_PR_AUDIT_ACT_ENABLED` not `true`): log `ISSUE_PR_AUDIT_ACT outcome=skipped reason=disabled`, no API call. Every failure exits 0.
2. `scripts/issue_pr_audit_run.sh`: add subcommand `act-issues` (function `ipa_act_issues`) to both `case` blocks and the header comment.
3. `.github/workflows/workflow-log-analysis.yml`: add step "File issue and PR audit fix issues" (`id: issue_pr_audit_act_issues`) after `issue_pr_audit_analyze` and before `issue_pr_audit_deliver`, with the audit's `if:` gate plus `steps.issue_pr_audit_analyze.outputs.report_valid == 'true'`, `timeout-minutes: 10`, `continue-on-error: true`, `env:` `GH_TOKEN: ${{ secrets.GH_PAT }}`, `ISSUE_PR_AUDIT_ENABLED`, `ISSUE_PR_AUDIT_ACT_ENABLED: ${{ vars.ISSUE_PR_AUDIT_ACT_ENABLED || 'true' }}`, `ISSUE_PR_AUDIT_ACT_MAX_ISSUES: ${{ vars.ISSUE_PR_AUDIT_ACT_MAX_ISSUES || '10' }}`, `PYTHONDONTWRITEBYTECODE: "1"`. Raise the job's `timeout-minutes` from 100 to 130 and extend the comment above it (the first phase that touches it does this; later ones leave it).
4. `.github/ai/label_contract.v1.json`: add `ai:audit-fix` ("Fix issue filed by the daily issue/PR audit").
5. `scripts/issue_pr_audit.py`: `state_update` (`:1508`) copies `complete_reports` from `act-issues.json` into the state under `filed_reports` (a list of report file names, capped at 120). `purge_candidates` (`:1547`) treats a report as processed when the processing report lists it (today's rule) or `filed_reports` lists it. Without either it still fails closed.
6. `scripts/apply_analysis_on_main.sh:161`: change the default of `APPLY_ANALYSIS_DOC_GLOB_EXTRA` from `analysis/issue-pr-audit-*.md` to `none`; update the header comment at `:112` and README row `:218`. The variable and its values keep working (§6).
7. `scripts/issue_pr_audit.py` `collect` (`:843`) and `render_model_input`: read the same `ai:audit-fix` listing (open issues only, titles and URLs) into the digest as `audit_fix_issues` and render it under "Open audit fix issues (cite instead of planning again)". `issue_pr_audit_act.py` reuses the digest's copy when present, so the listing is fetched once per run (§15).
8. Tests, README, fragments (`changed`: audit reports leave the queue).

### Phase 4: holds, operator and approval steps, resume

1. `scripts/issue_pr_audit_items.py` [new], stdlib only. It reads `raw.json`, `digest.json`, `actions.json` and, when present, `actions-private.json` and `act-issues.json` from the workdir. Subcommand `run --workdir --checkout --host --support-dir` does, in order:
   - **resume.** For every blocked entry in the act scope whose newest trusted `ai:audit-hold:v1` marker has no `state=`:
     - Read the fix issue once (`repos/<owner>/<repo>/issues/<m>`; at most 20 distinct reads per run, the rest wait a day).
     - Fix in the item's own repository: closed with `ai:merged` → met; closed without it → failed; open → unmet.
     - Fix in the host for a consumer item: met only when it is closed with `ai:merged` and the consumer's pin commit date is not older than the fix's `closed_at`. Read the pin from the consumer's `.github/workflows/ai-orchestrate-poll.yml` `uses: shubhodeep1/coding-workflows/...@<sha>` line (1 contents read per consumer per run) and the commit date from `repos/shubhodeep1/coding-workflows/commits/<sha>` (1 read per distinct pin), the same comparison as `scripts/orchestrate_poll_process.sh:19782-19800`. An unreadable pin is unmet.
     - Met: post one comment ("Fix <url> merged. The unblock judge takes this item again with a fresh set of rounds (audit cycle <k> of <max>).") ending in the marker with `state=done`. If the item carries none of the labels `unblock_ledger.py labels` prints, add `ai:blocked` (issue) or `ai:review-blocked` (pull request) so the scan lists it.
     - Failed: post the marker with `state=expired`. The item is actionable again in the next run.
     - Unmet for more than `ISSUE_PR_AUDIT_HOLD_MAX_DAYS` (default 14): leave the hold, add the item to `needs_action` with reason `hold_overdue`.
   - **apply.** For each action whose item is `actionable`, in report order, until `ISSUE_PR_AUDIT_ACT_MAX_UNSTICKS` (default 10, range 0-50) items have been changed in this run (resumes count):
     - An item with `ISSUE_PR_AUDIT_ACT_MAX_CYCLES` (default 2, range 1-5) ended holds gets no new hold or operator step: add it to `needs_action` with reason `cycle_cap`.
     - `fix_issue`: resolve the fix issue from `cause` (an `AUD-###` through `act-issues.json`, else through the marker listing; a listed URL as given). The fix must be in the item's repository or the host. Not filed yet: skip with `reason=fix_not_filed` (retried the next day). Otherwise post the hold comment: one fixed sentence naming the fix and saying the item resumes on its own when it merges, the model's `reason` in a fenced block headed "Audit diagnosis (model-written)", and the open marker with `cycle=<ended holds + 1>`.
     - `operator_step`: write a steps file and run `python3 -I -B <support-dir>/scripts/operator_step_issue.py upsert --repo <item repo> --key audit-<n> --source "Audit of #<n>" --steps-file <file>` (`dormant_until` = the placeholder when set). On exit 0 post one comment on the item (the tracker link, the step title, and "Continue this item with the code that needs this step switched off behind `<placeholder>`.") ending in the marker with `fix=operator-step ... state=done`. Add the item to `needs_action` with reason `operator_step`. When `cause` names an `AUD-###`, that plan is filed by Phase 3 as usual.
     - `approval_step`: upsert key `approve-<n>` with a script-written step ("Review the stop on #<n> and approve or reject it", instructions = the resume instruction for the item's gate label: `/approved` after review for `ai:awaiting-approval` and `ai:scope-blocked`; the `ai:guard-rejection:v1` comment's own hint for `ai:destructive-blocked`). No marker, no label change. Add to `needs_action` with reason `approval`.
     - `report_only` with `category` `product_decision`: add to `needs_action` with reason `decision`. Other `report_only` actions: nothing.
   - Write `act-items.json`: per item the action taken and its outcome, plus the `needs_action` list (repository, number, reason, tracker or item URL). For redacted repositories the file holds full names; it never leaves `RUNNER_TEMP` except through the Telegram step, which already prints full names (D7 of #10153).
   - Log `ISSUE_PR_AUDIT_HOLD item= fix= outcome=placed|exists|met|failed|unmet|overdue|skipped reason=` and `ISSUE_PR_AUDIT_ACT op=operator_step|approval_step item= outcome=`, with `private:<hash>#<n>` for redacted repositories.
   - All writes use the PAT directly, never the signing shim. Every failure is logged and exits 0.
2. `scripts/issue_pr_audit_run.sh`: add subcommand `act-items` (`ipa_act_items`). `.github/workflows/workflow-log-analysis.yml`: add step "Hold and resume audited items" (`id: issue_pr_audit_act_items`) after `issue_pr_audit_act_issues` (or after `issue_pr_audit_analyze` when Phase 3 is not merged) and before `issue_pr_audit_deliver`, gated on the audit's `if:` and `steps.issue_pr_audit_collect.outputs.digest_ready == 'true'`, `timeout-minutes: 10`, `continue-on-error: true`, `env:` `GH_TOKEN: ${{ secrets.GH_PAT }}`, the `ISSUE_PR_AUDIT_ACT_*` variables with their defaults, `ISSUE_PR_AUDIT_HOLD_MAX_DAYS: ${{ vars.ISSUE_PR_AUDIT_HOLD_MAX_DAYS || '14' }}`.
3. `scripts/unblock_ledger.py`: add `AUDIT_HOLD_RE` for the marker and `MAX_AUDIT_REOPENS = 2`. In `decide`, find the newest trusted `ai:audit-hold:v1 ... state=done` marker among the first `MAX_AUDIT_REOPENS` such markers on the item. Verdict markers, hold markers and invalid-verdict counts older than it are ignored for the per-item caps (`item_cap`, `still_blocked_24h`, `menu_exhausted`, `invalid_verdicts`, `MAX_HOLDS_PER_ITEM`). The per-project cap is unchanged. A third `state=done` marker changes nothing.
4. `scripts/unblock_scan.py` `select`: an item whose newest trusted `ai:audit-hold:v1` marker has no `state=` is skipped with reason `audit_hold`. An item whose newest trusted `state=done` marker is newer than its newest trusted `close` verdict marker (and within `MAX_AUDIT_REOPENS`) is not skipped as `parked` or `terminal_unchanged`. Extend the module docstring.
5. Tests, README "Issue/PR audit" and unblock judge sections, fragments (`added`).

### Phase 5a: the unblock judge resumes an item after an `_UNSET_OPERATOR_STEP` fix-up (S1)

1. `scripts/unblock_judge.sh:3024-3099`: read `UNBLOCK_OPERATOR_STEP_RESUME_ENABLED` (unset, empty or `true`: on; `false`: off; anything else: on with a warning, the convention of `UNBLOCK_SKIP_E2E_TEST_ITEMS_ENABLED`). When on and the item's `_UNSET_OPERATOR_STEP` fix-up is closed with `ai:merged`: do not record a `placeholder_retired` hold and do not post `escalated=operator_step`. Post one comment ("Operator step `<placeholder>` is recorded in <tracker link>. This item continues with that code off; the step is done at activation.") and run the same follow-up path a merged `descope` fix-up uses, which posts the stop's resume command. Log `UNBLOCK_JUDGE item= op=operator_step outcome=resumed_dark placeholder=`.
2. Hold loop (`:3189-3230`): when on, an unmet `placeholder_retired` hold whose fix-up is closed with `ai:merged` ends as met with `outcome=resumed_dark`. The `ai:workflow-heal` no-recurrence close (#9967, `:1466-1497`) is unchanged.
3. `scripts/unblock_ledger.py` `validate` (near `:1333-1349`): refuse an `operator_step` verdict whose `placeholder` is already recorded on the item in an earlier trusted verdict marker (`UsageError`: "operator step <name> was already recorded on this item; pick another verdict"). This bounds the loop: a second stop on the same step ends in the existing caps and the park.
4. `prompts/mode-judge-unblock.txt` and its `_templates` copy: say that an `_UNSET_OPERATOR_STEP` step no longer holds the item, so the fix-up must leave the item's own acceptance passing with the placeholder unset.
5. Tests, README (the "Acting" paragraph and a new variable row), fragments (`changed`).

### Phase 5b: setup steps reach the tracker; plan and implement stop blocking on run-time credentials (S2, S3)

1. `scripts/setup_required_operator_step.sh` [new]: arguments `--repo`, `--issue`, `--output-file`, `--support-dir`. It reads the `SETUP REQUIRED:` block of the model output (the lines `scripts/auto_decisions.py:213` already parses), builds one step per line (title: the first `UPPER_SNAKE` name in the line, else the first 80 characters; instructions: the line; `dormant_until`: that name when present), and runs `operator_step_issue.py upsert --key setup-<issue> --source "Setup for #<issue>"`. No block: exit 0 with no API call. `SETUP_OPERATOR_STEP_ENABLED=false`: exit 0. Any failure: `::warning` and exit 0. Log `SETUP_OPERATOR_STEP issue= steps= outcome=written|unchanged|none|disabled|failed`.
2. `scripts/orchestrate_parse_and_post_answer.sh`: after the auto-decision record is written, call the new script with the responder output (S3).
3. `prompts/mode-plan.txt:125-135` and `prompts/mode-implement.txt:209-217`, with their `_templates` copies: a credential, token, account or external resource the code needs only when it runs is not a `BLOCKED:` reason. Apply the placeholder rule of `prompts/mode-clarify-respond.txt:92-106` (name it as an `UPPER_SNAKE` secret or variable with no default; the code skips safely or fails closed) and list it in a final `SETUP REQUIRED:` block. `BLOCKED:` stays for input needed to write the plan or the code itself (an auth-walled URL's content, an undecided branch name, a commit that does not exist yet).
4. `.github/workflows/plan.yml` and `.github/workflows/implement.yml`: one new step each, after the model output is accepted, `run: bash "${SUPPORT_SCRIPTS_DIR:-scripts}/setup_required_operator_step.sh ..."`, `continue-on-error: true`, with the token the surrounding steps use for issue writes and `SETUP_OPERATOR_STEP_ENABLED: ${{ vars.SETUP_OPERATOR_STEP_ENABLED || 'true' }}`. Any output-contract check that rejects unknown trailing blocks is extended to accept `SETUP REQUIRED:`.
5. `scripts/stage_support_for_phase.sh`: add `setup_required_operator_step.sh` and `operator_step_issue.py` to the optional support lists of the plan, implement and clarify-respond phases (missing files stay a no-op).
6. Tests, README, fragments (`changed`).

### Phase 5c: gates and manual-merge stops write operator steps; the daily tick closes them (S4, S5, safety gates)

1. Add one shell function `gate_operator_step_upsert <repo> <key> <source> <title> <instructions>` to `scripts/label_helpers.sh` (already sourced by all five callers; confirm per caller, else source it). It runs `operator_step_issue.py upsert`, honours `GATE_OPERATOR_STEP_ENABLED` (default on), never fails its caller, and logs `GATE_OPERATOR_STEP key= outcome=written|unchanged|disabled|failed`.
2. Call it at:
   - `scripts/implement_handle_guard_block.sh` after the scope guard comment (`:288-307`) and the destructive guard comment (`:419-443`): key `approve-<issue>`, instructions = the hint text the comment already carries.
   - The automation-path plan hold (`plan.yml:3602`; the poller's twin at `scripts/orchestrate_poll_process.sh:23420`): key `approve-<issue>`, "Review the plan on #<n> and reply `/approved`, or grant the paths in `files_touched`".
   - `scripts/review_autofix_step_post_review_blocked_comment.sh`, case `auto_merge_disabled`: key `merge-<pr>`, "Merge PR #<n>, or set `ENABLE_AUTO_MERGE`".
   - `scripts/orchestrate_poll_process.sh:20339` and `:20353` (`final_merge_exhausted`): key `merge-<tracking issue>`, the comment's own list of causes.
3. `scripts/operator_step_issue.py`: add observable rule `item_resolved` to `tick --observable` for keys matching `^(approve|merge)-([1-9][0-9]*)$`: tick the entry when item `<n>` is closed, or carries none of `ai:scope-blocked`, `ai:destructive-blocked`, `ai:awaiting-approval`, `ai:review-blocked`, `ai:blocked`. One issue read per entry, at most 10 per run, a failed read leaves the entry open. Extend the module docstring's rule list.
4. Tests, README, fragments (`added`).

### Phase 6: private pass for consumer items

1. `scripts/issue_pr_audit.py`: add subcommand `render-input-private`. From `raw.json` it takes the actionable blocked items of redacted act-scope repositories (new first, then oldest; at most `ISSUE_PR_AUDIT_PRIVATE_MAX_ITEMS`, default 20), with the trusted-author text and log tails the public input leaves out, wrapped in `<untrusted_external_data>`, and the open heal and audit-fix issue lists. It writes `model-input-private.md` (mode 0600) and prints only a count.
2. `prompts/mode-issue-pr-audit-private.txt` [new] and its `_templates` copy: same role and untrusted-data rules. Output: one JSON object, nothing else: `{"actions": [<action contract; "item" is the full repository item key>], "fixes": [{"id": "PRV-###", "target": "upstream|item_repo", "repo": "<owner>/<repo> for item_repo", "title", "root_cause", "change", "tests", "items": ["<item keys>"]}]}`. A `fix_issue` action's `cause` is a `PRV-###` id or a listed issue URL. Text for an `upstream` fix must describe the defect in this repository's own terms and must not name the consumer.
3. `scripts/issue_pr_audit_run.sh`: add subcommand `analyze-private` (`ipa_analyze_private`): skip when disabled or when the count is 0 (`ISSUE_PR_AUDIT_PRIVATE outcome=skipped reason=disabled|no_items`); run the model through `ipa_run_model` with timeout `ISSUE_PR_AUDIT_PRIVATE_TIMEOUT_MINUTES` (default 15); never print model output; then run the new `issue_pr_audit.py validate-private`, which validates actions with `validate_actions` and writes `actions-private.json`.
4. Leak check in `validate-private`: for every `upstream` fix, reject it when `title`, `root_cause`, `change` or `tests` contains (case-insensitive) a redacted repository's full name, its bare name when that is 4 characters or longer, a `github.com/<owner>/<name>` URL of one, or the normalised title (12 characters or longer) of any redacted item. A rejected fix is recorded with `outcome=leak_rejected`, its actions become `report_only`, and its items go to `needs_action` with reason `leak_rejected`. Log `ISSUE_PR_AUDIT_PRIVATE fixes= upstream= item_repo= leak_rejected= actions=`.
5. Filing: `issue_pr_audit_act.py file-issues` (when Phase 3 is merged) also files the private fixes: `item_repo` fixes in the consumer with full text; `upstream` fixes in the host with the checked fields only and `private:<hash>#<n>` references. Both use the `ai:audit-fix:v1` marker (`report=<date> aud=PRV-###`) and count toward the same cap. When Phase 3 is not merged, the fixes are not filed and their actions skip with `reason=fix_not_filed`.
6. `.github/workflows/workflow-log-analysis.yml`: add step "Run private issue and PR audit pass" (`id: issue_pr_audit_analyze_private`) right after `issue_pr_audit_analyze`, with the audit's `if:` and `steps.issue_pr_audit_collect.outputs.digest_ready == 'true'`, `timeout-minutes: 20`, `continue-on-error: true`, and the same `env:` as the public model step plus `ISSUE_PR_AUDIT_PRIVATE_PASS_ENABLED`, `ISSUE_PR_AUDIT_PRIVATE_TIMEOUT_MINUTES` and `ISSUE_PR_AUDIT_PRIVATE_MAX_ITEMS`. No `GH_PAT`, Telegram or signing secret. `ipa_cleanup` removes `model-input-private.md` and `actions-private.json` at the end of the job.
7. The public report gains one line under `## Coverage` per redacted act-scope repository: `private pass: items=<n> actions=<n>` (counts only), written by `finalize`, not by the model.
8. Tests, README (D7 paragraph and variable rows), fragments (`added`).

### Phase 7: "Needs your action" in the daily Telegram message

1. `scripts/issue_pr_audit.py` `render_telegram` (`:1628`): when `act-items.json` or `act-issues.json` exists in the workdir, start the message with "Needs your action (<n>)": one line per `needs_action` entry grouped by reason (`operator_step`, `approval`, `decision`, `cycle_cap`, `hold_overdue`, `leak_rejected`) with repository, number and the tracker or item link; then one line per act-scope repository that has an open "Operator steps waiting" issue in the open snapshot, with its link. Then "Acted today: <n> issues filed, <n> items held, <n> resumed". The existing blocked list follows unchanged.
2. `telegram_decision` (`:1618`): the `empty` skip does not apply when the section has at least one entry. The once-per-UTC-day rule and the other skips are unchanged.
3. `ipa_telegram` (`scripts/issue_pr_audit_run.sh:306`): pass the workdir files; still `tg_send_report_msg`, plain text, parts of at most 3,900 characters.
4. Tests, README, fragments (`changed`).

## Files & Modules

- `scripts/issue_pr_audit_act.py` [new] (Phase 3)
- `scripts/issue_pr_audit_items.py` [new] (Phase 4)
- `scripts/setup_required_operator_step.sh` [new] (Phase 5b)
- `prompts/mode-issue-pr-audit-private.txt` [new], `prompts/_templates/mode-issue-pr-audit-private.txt` [new] (Phase 6)
- `tests/test_issue_pr_audit_act.py` [new], `tests/test_issue_pr_audit_items.py` [new], `tests/test_setup_required_operator_step.py` [new]
- `scripts/issue_pr_audit.py` (Phases 1, 2, 3, 4, 6, 7)
- `scripts/issue_pr_audit_run.sh` (Phases 2, 3, 4, 6, 7)
- `scripts/check_issue_pr_audit_report.py` (Phase 2)
- `prompts/mode-issue-pr-audit.txt`, `prompts/_templates/mode-issue-pr-audit.txt` (Phase 2)
- `.github/workflows/workflow-log-analysis.yml` (Phases 1, 3, 4, 6)
- `.github/ai/label_contract.v1.json` (Phase 3)
- `scripts/apply_analysis_on_main.sh` (Phase 3)
- `scripts/unblock_scan.py`, `scripts/unblock_ledger.py` (Phase 4); `scripts/unblock_judge.sh`, `scripts/unblock_actions.py`, `scripts/unblock_ledger.py`, `prompts/mode-judge-unblock.txt`, `prompts/_templates/mode-judge-unblock.txt` (Phase 5a)
- `prompts/mode-plan.txt`, `prompts/_templates/mode-plan.txt`, `prompts/mode-implement.txt`, `prompts/_templates/mode-implement.txt`, `.github/workflows/plan.yml`, `.github/workflows/implement.yml`, `scripts/orchestrate_parse_and_post_answer.sh`, `scripts/stage_support_for_phase.sh` (Phase 5b)
- `scripts/label_helpers.sh`, `scripts/implement_handle_guard_block.sh`, `scripts/review_autofix_step_post_review_blocked_comment.sh`, `scripts/orchestrate_poll_process.sh`, `scripts/operator_step_issue.py`, `scripts/stage_support_for_phase.sh` (Phase 5c)
- Tests: `tests/test_issue_pr_audit.py`, `tests/test_check_issue_pr_audit_report.py`, `tests/test_workflow_issue_pr_audit_wiring.py`, `tests/test_apply_analysis_on_main.py`, `tests/test_unblock_judge.py`, `tests/test_operator_step_issue.py`, `tests/test_plan_clarify_blocked_output.py`, plus the test inventory (`tests/inventory_parity.py`) and the CI test lists for every new test file
- `README.md`, one `agents.d/` fragment and one `changelog.d/` fragment per phase

## Data Model / Index Changes

None. `analysis/issue_pr_audit_state.json` gains one optional key, `filed_reports` (Phase 3); a state file without it reads as an empty list.

## Tests

All new tests are offline unit tests with a fake `gh` (the pattern of `tests/test_issue_pr_audit.py` and `tests/test_operator_step_issue.py`). Each phase runs the pre-push affected-test gate.

- **Phase 1.** Each tracker label yields no latch; `ai:security-audit` plus `ai:needs-human` yields none; `ISSUE_PR_AUDIT_TRACKER_LABELS=none` restores today's result; a tracker that was "known" disappears from the next state.
- **Phase 2.** `validate_actions`: each rule of the contract, duplicates, unknown items, over-long and marker-bearing text. `finalize_report`: valid, partial, missing and malformed sections; the deterministic lines. Checker: accepts a report with and without `## Actions`; rejects the heading out of order. Prompt contract: the heading and the schema are present in both prompt files.
- **Phase 3.** Plan parsing across two reports; skip on a tracking URL; marker dedupe (open and closed issues, untrusted author ignored); the cap and the oldest-first order; failed create is not retried; disabled makes no call; §19 rewrite; `filed_reports` in the state and the purge rule; `apply_analysis_on_main.sh` default (`none`) and the explicit old value; workflow wiring (step order, `if:`, env, no `GH_PAT` in a model step).
- **Phase 4.** Hold placement (fenced model text, marker, idempotence, `fix_not_filed`); resume: same-repository met / failed / unmet, upstream met only with a pin not older than the close, unreadable pin unmet, overdue; a block label is added only when none is present; cycle cap; the unstick cap counts resumes; operator step (upsert arguments, the `state=done` marker, a failed upsert posts no marker); approval step text per gate label; redacted names never in the log. Ledger: counters restart after a `state=done` marker; a third marker is ignored; an untrusted author's marker is ignored. Scan: `audit_hold` skip; a reopened parked item is selected; a parked item without a marker is still `parked`.
- **Phase 5a.** Flag on / off / invalid; merged fix-up leads to the resume command; an open `placeholder_retired` hold ends as `resumed_dark`; the heal no-recurrence path is unchanged; a repeated placeholder is refused by `validate`.
- **Phase 5b.** Block parsing (names, no name, empty block, no block); idempotent upsert; disabled; failure exits 0; prompt wording in the four prompt files; `BLOCKED:` parsing tests still pass.
- **Phase 5c.** Each site calls the helper once with its key; the helper never fails the caller; `item_resolved` ticks on a closed item and on lost gate labels, not otherwise, with at most 10 reads.
- **Phase 6.** Private input holds only act-scope redacted repositories and respects the item cap; the leak check rejects a full name, a bare name, a URL and an item title, in any case, and accepts clean text; a rejected fix downgrades its actions; no private name in the log line, the report or the Coverage line; no model call when there is no item; wiring test: the step has no `GH_PAT`, and `actions-private.json` is in no `upload-artifact` path.
- **Phase 7.** Section rendering per reason; byte-identical output without act files; the `empty` skip is lifted only by a non-empty section; one send per UTC day.
- **End to end (manual, once, after Phases 1 to 4 are merged):** dispatch `workflow-log-analysis.yml` with `issue_pr_audit=true`; check the `ISSUE_PR_AUDIT_ACT` and `ISSUE_PR_AUDIT_HOLD` log lines, the filed issues' markers and labels, and one hold comment. This is a check, not a gate: the next 06:00 run does the same.

## Risks & Mitigations

- **A model-written diagnosis is wrong and an item is held on the wrong fix.** The hold ends when that fix closes; the item gets one more cycle with a new diagnosis; after 2 cycles it is listed for a person. The fix issue itself goes through clarify and plan, which re-validate it.
- **Untrusted text reaches a trusted-author comment through the model.** Model text is only ever inside a fenced block under a fixed heading, with markers, control characters and leading `/` stripped; the unblock ledger and scan parse markers only at the fixed positions they already use.
- **The first run meets a backlog (17 plans, about 15 real blocked items).** The caps spread it over two runs: 10 issues and 10 items per run.
- **A filed plan duplicates work in flight.** The model input lists open heal and audit-fix issues, a plan with a tracking URL is skipped, and the marker stops re-filing. A plan already implemented (AUD-008 after Phase 1) ends in the planner's existing "already satisfied" no-op path. ACCEPTED — at most one redundant issue per such plan.
- **A resumed item needs the operator step to pass its own validation.** It stops again, the judge's caps apply, the same placeholder cannot be chosen twice (Phase 5a step 3), and the item is parked and listed under "Needs your action".
- **Private text leaks into this public repository.** The private pass output never leaves `RUNNER_TEMP`; upstream text is checked against every redacted name and title; logs and the report carry counts and `private:<hash>#<n>` only; tests cover each path. A check failure downgrades to a Telegram line (Telegram already carries full names).
- **A consumer runs older scan and ledger code than the executor expects.** An `ai:audit-hold:v1` marker is inert there: the item stays parked, as today, until the consumer syncs.
- **More API calls with `GH_PAT`.** Bounded as listed under Constraints (§15), about 60 calls on a full run, once a day.
- **`collect-logs` runs longer.** The timeout rises to 130 minutes; every new step has its own timeout and `continue-on-error: true`, so the report and the existing Telegram message still go out.
- **Audit reports leave the queue while Phase 3's executor is off.** Setting `ISSUE_PR_AUDIT_ACT_ENABLED=false` without restoring `APPLY_ANALYSIS_DOC_GLOB_EXTRA` leaves plans unfiled. The README row for the switch says so, and the rollback line of Phase 3 names both.

## Rollout

- Every behaviour ships on by default behind its own switch: `ISSUE_PR_AUDIT_ACT_ENABLED`, `ISSUE_PR_AUDIT_PRIVATE_PASS_ENABLED`, `UNBLOCK_OPERATOR_STEP_RESUME_ENABLED`, `SETUP_OPERATOR_STEP_ENABLED`, `GATE_OPERATOR_STEP_ENABLED`, and `ISSUE_PR_AUDIT_TRACKER_LABELS=none` for Phase 1.
- This repository runs each phase from `main` on the next 06:00 UTC run (the audit) or the next poller tick (Phases 4 scan change, 5a, 5b, 5c). Consumers get the script and prompt changes with the next `@stable` release through `update_workflows.yml`; nothing is needed in a consumer.
- No migration. Existing parked items are picked up by the act stage as actionable known items. Existing `placeholder_retired` holds end through Phase 5a step 2.
- No activation gate needs a person: no new secret, variable, setting or account. Every new variable is optional.
- Hand-off: after this plan PR is approved, `/implement-plan-claude docs/plans/issue-pr-audit-act-and-operator-steps-plan.md`.

## References

- #10153 (daily issue/PR audit); `analysis/issue-pr-audit-2026-11-29.md` (AUD-008, AUD-009), `analysis/issue-pr-audit-2026-11-30.md`
- `docs/plans/confine-human-steps-to-activation-plan.md`, `docs/plans/pipeline-human-wait-elimination-plan.md`, `docs/plans/remove-unattended-pipeline-stuck-states-plan.md`, `docs/plans/unattended-claude-pipeline-completion-plan.md` (needs-human digest, decision D6)
- #8291 (stuck-states project), #9967 (`placeholder_retired` on heal items), #10118 (daily operator-step tick), #10383 (fix-up head routing)
- `CLAUDE.md` §1, §4, §6, §14, §15, §18, §19, §20, §27, §30, §33
