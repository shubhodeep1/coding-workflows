<!-- workflow-log-analysis: window_start=2027-01-01T16:04:20Z window_end=2027-01-01T18:40:52Z run=53181487487 -->
Checkpoint: read `.claude/hooks/prepush_affected_tests.py` (`baseline_first_failure`, summary writer), `scripts/ai_memory.py` (`cmd_retrieve`), `scripts/ai_memory_lib.py` (`read_memory_root_from_branch`, `_run_memory_read_with_retry`), `scripts/memory_helpers.sh` (`_memory_clone_detail_category`), `scripts/review_autofix_step_prepush_test_gate.sh` (run1/repair/run2 flow), `.github/workflows/plan.yml` and `orchestrate_poll.yml` (failing steps). I have enough evidence for the report.

## Executive Summary

This report is built only from `analysis_context.json`. The run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was not mounted, so no step log or `errors/`/`slow/`/`recent/` folder could be read. `coverage` lists no failed or truncated repositories, and `insufficient_data` is false. Overall health is good: 4 failures in 1,355 runs (0.3%); 782 runs were skipped or otherwise non-terminal.

- **Semble has failed in every review run that tried to use it.** All 4 lazy bootstraps failed at `stage=install_unavailable` (runs 53165748832, 53173848667, 53164355117, 53168730676), costing 39,702 ms in total. Semble answered no queries in the whole window. The stage telemetry added in PR 12720 does its job, but that stage covers four sub-causes in `scripts/install_semble.sh` that nothing tells apart. Fix: add one fixed sub-reason token. Impact: unblocks the Semble rollout in review_autofix. Confidence: high.
- **The pre-push gate re-runs the whole test selection after it has already timed out.** Run 53165748832 took 998s for the first run, 57s for the repair and 997s for the second run, against a 900s limit (2,053s step). The second run should re-run only the failed and not-started tests when the first run hit the timeout. Estimated saving: about 10-15 minutes of runner time per affected review (inference). Confidence: medium.
- **Two of the four failures logged their reason at the source, but the reason never reached the report.** Plan-autopilot apply (run 53168228394, after a $3.47, 47-turn audit) and `Resolve integration ref` (run 53169111831, 94s) both log fixed `reason=` tokens. The collector parses neither `PLAN_AUTOPILOT` nor `INTEGRATION_REF_RESOLVE` lines. Fix: parse them into run-row fields, the way `IMPLEMENT_RUN_RESULT` is already parsed. Confidence: high.
- **`check_failure_triage.yml` deletes a local action that the runner still needs at job end.** It prunes `.codex-workflow-src/.github/actions/install-claude`, but that action's `actions/cache@v5` step needs `action.yml` when the job finishes. Run 53181116078 ended green with a post-job `##[error]`, and the npm cache was never saved. Fix: add one more keep-name to the prune. Confidence: high.
- **The pre-push gate showed `}}` as the merge-base error for all 7 unverified tests** in multi-user-ai-agent PR #467 (run 53182088026). `baseline_first_failure` falls back to the last non-empty line even when it is only punctuation. Fix: skip punctuation-only lines. Confidence: high for the mechanism, medium for the cause of the unreadable baselines.
- **Cost:** $83.26 of Claude spend across 49 calls. Implement accounts for $37.90 and review_autofix for $35.30. The Claude prompt-cache hit rate is 0.928 overall, but only 0.775 in review_autofix. The only cost items that are not previously decided are the wasted audit spend and the Semble time above. Confidence: high.

## Speed Optimizations

**S1. Scope the pre-push gate's second run to failed and not-started tests when the first run hit its timeout.** This is on the critical path of every review that repairs a timed-out gate.
- Evidence: coding-workflows run 53165748832, job `review / codex-agent`, step `Pre-push affected-test gate` (2,053s, the slowest step): `prepush_run1_secs=998`, `prepush_repair_secs=57`, `prepush_run2_secs=997`, `prepush_timeout_secs=900`, `prepush_hit_timeout=true`. Two implement runs had the same step as their slowest, without gate-timing fields, so the same cause there is an inference: tele-funtoken 53166922851 (2,341s, with `IMPLEMENT_REPAIR`) and coding-workflows 53165756624 (2,086s).
- Root cause: in `scripts/review_autofix_step_prepush_test_gate.sh` (lines 1657-1678), a kept repair always calls `review_prepush_test_gate_run_once "${run2}"` with the full selection and the same `rpg_timeout`. A selection that timed out once will time out again.
- Exact change: when the first run's result shows a timeout (`not_run > 0` or unfinished ranks), write its PR-caused failures plus its not-started tests to a list. Pass that list to `prepush_test_gate_run.sh --tests-only`, which `scripts/heal_reproduce.sh` already uses. Keep the full second run when the first run finished in time. Log `rerun_scope=full|failed_and_not_run` on the final gate line. Apply the same change to `scripts/implement_step_prepush_test_gate.sh`. Final CI still runs the full suite.
- Estimated saving: about 800-900s per affected run (inference, since the size of the list is unknown).
- Risk: medium. A repair that breaks a test that passed in the first run is caught by final CI instead of the gate.
- Finding check: new — no entry in `analysis/recommendation-processing-report.md` about the scope of the second run; the 12-31-2 Speed 1 rows (PR 12723, PR 12732) added only the timing fields that surface this.

**S2. Time the AI-memory branch clone in `retrieve` telemetry.** About 12-35s per run goes to reading the memory branch (micro to medium, pre-model).
- Evidence: from `duration_ms` minus `select_duration_ms` (the `select_duration_ms` window already includes the LLM keyword call). LLM-keyword retrieves: 35.4s − 4.0s (53165748832), 38.6s − 4.0s (53168737598), 34.5s − 3.5s (53173848667), 33.4s − 3.1s (53164355117), 38.1s − 3.6s (53168730676). Plain retrieves: 16.6s − 0.24s (53172113195) and 15.2s − 0.22s (53166922851).
- Root cause (inference): `read_memory_root_from_branch` in `scripts/ai_memory_lib.py` does a full depth-1 checkout of the memory branch plus `_sync_memory_reference_files` before selection, and none of that is timed separately.
- Exact change: add `clone_ms` to the successful `retrieve` telemetry in `scripts/ai_memory.py::cmd_retrieve`. Record ops already use that key (`clone_ms=result.get("clone_ms", 0)`). Add `retrieve_clone_ms_max` to `AI_MEMORY_SUMMARY_INT_KEYS` in `scripts/collect_workflow_logs.py`. If clone time dominates, a sparse or `--filter=blob:none` read becomes a data-backed follow-up.
- Estimated saving: none directly; it would decide a 10-30s-per-run optimisation.
- Risk: low (telemetry only, stdout JSON unchanged).
- Finding check: new — the prior applied rows (PR 12207 `duration_ms`/`select_duration_ms`, PR 12399/12410 `retrieve_select_duration_ms_max`) do not split out the clone, and this window shows the 12-35s gap is not selection.

Not listed because previously decided: CI shard length and queue (CI p95 5,821s, CI runner wait p95 5,157s) and hosted-runner waits (auto_release_stable 53181118027 waited about 8 minutes, clarify 53181872320 about 3 minutes).

## Cost Optimizations

**C1. Make plan-autopilot apply failures visible so the $3.47 audit is not re-run blind.**
- Evidence: multi-user-ai-agent run 53168228394, job `poll / plan_autopilot`. `Run plan audit` took 565s and cost $3.469685 over 47 turns (`PLAN_AUDIT:success:result_success`). `Apply plan audit changes` then failed in 0s.
- Root cause: `cmd_apply` in `scripts/plan_autopilot.py` logs `PLAN_AUTOPILOT outcome=error reason=<token> stage=apply`, but `scripts/collect_workflow_logs.py` has no `PLAN_AUTOPILOT` parser. Because `Write plan autopilot marker` is not saved on errors, the next tick re-audits.
- Exact change: see R2.
- Estimated saving: $3.47 per repeated audit.
- Quality risk: none.
- Finding check: new — the report has only the `PLAN_AUTOPILOT_AUDIT_SIZE` row (PR 12067), nothing on apply-failure visibility.

**C2. Stop paying for a Semble bootstrap that always fails (diagnose first).**
- Evidence: 4 bootstraps, 4 failed, 4 unused, 39,702 ms total, 0 Semble queries and 0 logged query bytes in the window. Semble is not reducing prompt expansion anywhere. Serena is disabled everywhere (`SERENA_ENABLED: false`) and has no query, fallback or probe telemetry.
- Exact change: see R1.
- Estimated saving: about 10s per review run, and the reviewer-context prompt reduction Semble was meant to provide.
- Quality risk: none.
- Finding check: new — the prior rows cover bootstrap time and index cache (rejected) and `stage=` (applied, PR 12720), not the install sub-cause now shown by `install_unavailable` on 4 of 4 runs.

Not listed because previously decided: review_autofix Claude cache hit 0.775 with 4.74M cache-write tokens, clarify cache hit 0.248 ($0.87 for 212 output tokens), and prompt-cache layout in general.

## Reliability Improvements

**R1. Tell the four causes behind the Semble `install_unavailable` failure apart.** This should turn a masked, 100%-failed rollout into a fixable one.
- Evidence: `semble_bootstrap_failed_stages={"install_unavailable":1}` with `semble_fallback_targets={"reviewer-context":1}` in each of runs 53165748832 (8,885 ms), 53173848667 (9,170 ms), 53164355117 (8,967 ms) and 53168730676 (12,680 ms). That is 4 of 4 runtime fallbacks. The 16 `contract-test` fallbacks in CI (runs 53164062432, 53166510688, 53163268214, 53168846229; 4 each) are healthy test paths. This is a broken rollout hidden behind fail-open, not a rare fail-open.
- Root cause category: configuration or dependency. `semble_ensure_ready` in `scripts/semble_helpers.sh` (line 359) uses `install_unavailable` whenever `install_semble.sh` exits 0 with result `unavailable`. That happens in four places: no neutral cwd (line 213), `${SEMBLE_PYTHON_BIN}` missing (167), `mktemp` failed (176), pip failed (201), or pip succeeded but `binary_matches_pin` failed (234).
- Exact fix: have `mark_unavailable` take a fixed token (`neutral_cwd|python_missing|mktemp_failed|pip_failed|pin_mismatch`) and write it as a second line of `SEMBLE_INSTALL_RESULT_FILE`. The first line stays `unavailable`; note that the current equality check against `available` already reads the whole file. Have `semble_helpers.sh` append `install_detail=<token>` to the `SEMBLE_BOOTSTRAP ... state=failed` line, and add `semble_bootstrap_install_details` next to `semble_bootstrap_failed_stages` in `scripts/cost_audit.py`.
- Expected impact: names the fix for 100% of review Semble fallbacks.
- Fail-open: unchanged; every path still falls back.
- Finding check: new — cites the applied stage row (PR 12720, 12-31-2 Reliability 1); this window shows that stage is not specific enough.

**R2. Put the plan-autopilot and integration-ref failure reasons into run rows.** Two of the window's four failures had no diagnosed cause.
- Evidence: run 53168228394 failed at `poll / plan_autopilot` › `Apply plan audit changes`. Run 53169111831 (tele-funtoken, `AI Plan [issue:7362]`) failed at `plan / plan` › `Resolve integration ref` after 94s. Both run rows carry only `failure_point`.
- Root cause category: observability. `plan_autopilot.py::log_line` prints `PLAN_AUTOPILOT outcome=error reason=… stage=apply`. `.github/workflows/plan.yml` prints `INTEGRATION_REF_RESOLVE outcome=resolver_unavailable reason=pin_failed|stage_failed|script_missing` and replays `CI_TRIAGE_PR_BRANCH_ROUTING … reason=…`. `scripts/collect_workflow_logs.py` matches none of these prefixes.
- Exact fix: add anchored parsers modelled on `IMPLEMENT_RUN_RESULT_LINE`, producing a `plan_autopilot` row field (`outcome`, `reason`, `stage`) and an `integration_ref` field (`outcome`, `reason`). Use closed token allowlists and fall back to `other`.
- Expected impact: makes the reasons for 50% of this window's failures visible without log downloads.
- Fail-open: collector only; a parse miss leaves the field absent.
- Finding check: new — no entry for either prefix; the 12-30 EXPR-001 row (PR 12615) changed how that step reads inputs, not what the collector reports.

**R3. Keep `install-claude` when `check_failure_triage.yml` prunes the support checkout.**
- Evidence: tele-funtoken run 53181116078 (job `triage`, success) logged a post-job `##[error]`: "Can't find 'action.yml' … under `.codex-workflow-src/.github/actions/install-claude`". The same run logged `CLAUDE_POOL cleanup removed=true`, so the Claude-engine branch ran.
- Root cause category: workflow lifecycle. Lines 726-736 keep only `claude-pool-token` and `upload-web-egress-records`, but `Install Claude Code CLI` (line 524, which also runs when `dedup_gate == 'true'`) uses the composite `install-claude`. That action's `actions/cache@v5` step (`Cache npm downloads`) has a post step that needs `action.yml`. This is the only workflow with this prune pattern.
- Exact fix:
```bash
find .codex-workflow-src/.github/actions -mindepth 1 -maxdepth 1 ! -name claude-pool-token ! -name upload-web-egress-records ! -name install-claude -exec rm -rf {} +
# and in the elif branch:
find .codex-workflow-src/.github/actions -mindepth 1 -maxdepth 1 ! -name upload-web-egress-records ! -name install-claude -exec rm -rf {} +
```
  Keep the existing `! -L` symlink guards, and add `[ ! -L .codex-workflow-src/.github/actions/install-claude ]` to the condition.
- Expected impact: removes a false error annotation on green triage runs, and lets the npm cache save on a key miss.
- Rollback: drop the two keep-names.
- Finding check: new — `install-claude` does not appear in the processing report.

**R4. Stop using punctuation-only lines as the merge-base error in the gate summary.**
- Evidence: multi-user-ai-agent run 53182088026 (issue_pr_status, PR #467). Seven test files were Unverified as `baseline_names_unreadable (merge-base: }})`: memory, phase4-regression, user-session, agent-task, integration/api, skills-executor and vector-search. All 4 acceptance targets were `unmet`, and PR #467 still merged into `orchestrator/project-459`.
- Root cause category: parser. `baseline_first_failure` in `.claude/hooks/prepush_affected_tests.py` (lines 1571-1590) falls back to "the last non-empty line". For this TypeScript/vitest output, that line was `}}`. It is an inference that the tail ended in a JSON dump.
- Exact fix: in that fallback, skip lines matching `^[\s{}\[\](),;:]*$` and return `""` if nothing remains, so the summary omits the merge-base note instead of showing noise. Mirror the change in `workflow-templates/.claude/hooks/prepush_affected_tests.py` and add a test next to `tests/test_review_prepush_test_gate.py:2214`. Why the baseline names were unreadable for the TypeScript consumer still needs step logs.
- Expected impact: diagnostic quality for every unverified baseline in JavaScript/TypeScript consumers.
- Fail-open: unchanged.
- Finding check: new — neither `baseline_names_unreadable` nor `baseline_first_failure` appears in the report.

No `BREAK_GLASS` or `CONTEXT_BUDGET_WARN` lines were seen (0 in every family), so there is no rubric or prompt-size pressure signal. There were no `SERENA_FALLBACK` or `SERENA_PROBE` lines.

## AI Memory Health

- Retrieves seen: 8. Hits: 7 (87.5%); the one miss was `retrieve_miss_no_eligible` in tele-funtoken 53168792106 (0 records considered, 197 tokens).
- Keyword method: `llm` 6, `plain` 2, `none` 0. `plain` appears only in the tele-funtoken implement runs 53172113195 and 53166922851, which considered 1 and 2 records.
- Average `estimated_tokens` is 995 (7,962 over 8 retrieves). `token_budget` is not in the summary fields, so the budget ratio cannot be computed.
- No `enabled: false` or `unavailable` entries.
- Push retries: max 3 (`non_fast_forward`) in 53165748832 and 2 in 53172113195. Memory push contention is previously decided, so it is not listed.
- Fail-opens: 53172113195 had 4 (`force-tick-get` 2, `force-tick-put` 2, `stderr=clone_failed`, `clone_detail=other` ×4). multi-user-ai-agent 53182088060 had 2 (`force-tick-put`, `push_failed`).

**M1. Extend `_memory_clone_detail_category` so force-tick clone failures stop landing in `other`.**
- Evidence: all 4 clone fail-opens in run 53172113195 were classified `other`.
- Root cause: `scripts/memory_helpers.sh` lines 112-124 match only auth, not_found, network, disk and shallow. Common git clone errors fall through, for example "destination path … already exists and is not an empty directory" and "The requested URL returned error: 5xx".
- Exact change: add `dest_exists` (`already exists and is not an empty directory`) and `server_error` (`returned error: 5[0-9]{2}`) ahead of `other`, and add both to the allowlist `case` at line 160. Stderr contents stay unlogged.
- Impact: tells a cleanup bug apart from a GitHub 5xx for force-tick fail-opens.
- Finding check: recurring — `clone_detail` was applied (PR 12534, 12-27 R2), and this window still shows 4 of 4 unclassified.

## GH API Call Audit

- Poller PAT calls per run: tele-funtoken 87 (run 53181219600; `process_tracking:70`), multi-user-ai-agent 79 (53181162973; `process_tracking:63`), fun-token-multi-chain 58 (53181148600; `process_tracking:40`), mongo-explorer 27, binance-blessings 27, bitsafe.io 25, fbc_shutdown 25 (`unblock_scan:6` is top for the idle repos).
- Lowest remaining core budget: 1,943 (tele-funtoken 53181219600), above `POLL_OPTIONAL_PAT_FLOOR=1500`.
- The review sweep (53180891834) made 32 calls: `sweep_enumerate:17`, `sweep_ci_cancelled_rerun:5`, 14 paginated pages.
- No HTTP 429 or secondary-limit events in any summary.
- There are no new recommendations. `process_tracking` volume was previously decided (2026-12-30 entry and the 12-31 GH API 1 rejection), and no unbatched loop outside it was seen.

## Prompt Cache & Memory System

- Claude: cache read 92.85M, write 7.23M, hit rate 0.928 overall. By family: implement 0.972, orchestrate_poll 0.965, review_autofix 0.775, orchestrate 0.618, clarify 0.248.
- OpenRouter (review_autofix only): `cache_hit_rate_coverage` 0.9375, `cache_hit_rate_usage_available` 0.838, 11.89M read and 1.28M write against 1.01M prompt tokens. One call had no usage data.
- Per-run `cache_hit_rate` ranges from 0.685 (53168730676) to 0.891 (53164355117).
- No `CONTEXT_BUDGET_WARN` pressure.
- The cache-write-heavy review panel and clarify's low hit rate fall under prompt-cache layout, which is previously decided, so there is no new recommendation. Memory retrieval is covered under AI Memory Health and S2.

## Orchestrator Health

- Poller: 104 runs, 89 success, 14 cancelled, 1 failure (53168228394, plan-autopilot apply; see R2/C1). The cancellations (53181608831, 53180995513, 53180926105) are `cancelled_before_first_step`, which is the concurrency group replacing a pending run. That was previously decided.
- `orchestrate_clarify_respond`: all 86 runs skipped. There are no clarification loops.
- multi-user-ai-agent project 459 is progressing: PR #467 merged into `orchestrator/project-459`, and child issue #461 closed with `reason=declared_integration_branch`. It merged with `ai:acceptance-unmet` and a failed pre-push gate (`tests/negative-instructions.test.ts`). Whether project validation catches this is not visible.
- `auto_release_stable` 53181118027 reported `AUTO_RELEASE_PENDING_FIXES count=32` and `release_in_flight`.
- Indicators to track:
  - plan-autopilot apply failures by `reason`, once R2 lands
  - child PRs merged into integration branches with `ai:acceptance-unmet`
  - `AUTO_RELEASE_PENDING_FIXES count`
  - poller PAT `remaining` minimum (1,943 this window)

## Pipeline Flow Bottlenecks

- **Compute:** pre-push gates dominate implement and review. The gate was the slowest step in 53165748832 (2,053s), 53166922851 (2,341s), 53165756624 (2,086s) and 53168730676 (693s). Implement's `Run Codex implementation` took 2,812s in 53172113195. S1 is the top end-to-end fix.
- **Waiting inside a job:**
  - `Enable auto-merge on PR` waited 2,147s (`auto_merge_wait waited_s=2100 ci_state=success`, 53173848667), within the 45-minute budget.
  - `deterministic-skip-merge` took 2,761s (53171100666).
  - `Integration post-sync test repair` took 2,850s (53168792106).
- **Queueing:** review_autofix runner wait p50 526s and p95 2,109s; CI p95 5,157s. Previously decided.
- **Retry:** none (every run was attempt 1).
- **Merge/conflict:** one conflict-resolver pass (53168792106, $2.71).

S1 is the only new critical-path item:
- **S1 (cross-reference).** Shrinking the second gate run cuts implement and review wall-clock time for every timed-out gate with a repair.
- Finding check: new — same finding as S1.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
456 runs, 1 failure (CI quick 53164535266 at `Prompt tier budget`, the gate working as designed), 23 cancelled. Claude spend $34.49; OpenRouter 14.26M total tokens. Bottlenecks: CI shards (up to 1,552s), pre-push gate (2,053s), auto-merge wait (2,147s).
1. S1, scope the second pre-push run after a timeout. Finding check: new — run 53165748832, no prior verdict.
2. R1, add the Semble install sub-reason token. Finding check: new — 4 of 4 `install_unavailable`; prior stage row PR 12720.
3. S2, add `clone_ms` to retrieve telemetry. Finding check: new — 30-35s non-selection retrieve time in 5 runs.

### shubhodeep1/tele-funtoken-msg-scoring
323 runs, 2 failures: 53175013521, a consumer ruff S110/S112 gate; and 53169111831 at `Resolve integration ref`. Highest Claude spend: $40.61, mostly implement (53166922851 $20.31, 53172113195 $17.59).
1. R2, parse the `INTEGRATION_REF_RESOLVE` reason. Finding check: new — run 53169111831.
2. M1, add `clone_detail` tokens. Finding check: recurring — 4 `other` in 53172113195; prior PR 12534.
3. R3, keep `install-claude`. Finding check: new — run 53181116078.

### shubhodeep1/multi-user-ai-agent
346 runs, 1 failure (53168228394, plan-autopilot apply after a $3.47 audit).
1. R2, parse the `PLAN_AUTOPILOT` reason. Finding check: new — run 53168228394.
2. R4, skip punctuation-only merge-base lines. Finding check: new — `}}` ×7 in 53182088026.
3. M1, add `clone_detail` tokens (force-tick `push_failed` fail-opens ×2 in 53182088060). Finding check: recurring — prior PR 12534/11909; fail-opens persist.

### shubhodeep1/binance-blessings
83 runs, 0 failures. Claude spend $4.70 (poller 53181028986, 610s). No repo-specific defect found.
1. R2 (shared collector). Finding check: new — applies to all repos; evidence in 53168228394 and 53169111831.
2. R3 (shared triage workflow). Finding check: new — evidence in 53181116078.
3. S1 (shared review gate). Finding check: new — evidence in 53165748832.

### shubhodeep1/fun-token-multi-chain
44 runs, 0 failures, no AI spend logged. The poller made 58 calls (`process_tracking:40`, previously decided).
1. R2. Finding check: new — shared collector; evidence in other repos' runs.
2. R3. Finding check: new — shared workflow; evidence in 53181116078.
3. No repo-specific action supported by this window. Finding check: new — no run here shows a defect.

### shubhodeep1/mongo-explorer
34 runs, 0 failures. Poller 53181375785: 27 calls, remaining 2,155.
1. R2. Finding check: new — shared collector.
2. R3. Finding check: new — shared workflow.
3. No repo-specific action supported. Finding check: new — no defect seen in this repo's runs.

### shubhodeep1/fbc_shutdown
35 runs, 0 failures. Poller 53180995374: 25 calls.
1. R2. Finding check: new — shared collector.
2. R3. Finding check: new — shared workflow.
3. No repo-specific action supported. Finding check: new — no defect seen in this repo's runs.

### shubhodeep1/bitsafe.io
34 runs, 0 failures. Poller 53181117290: 25 calls, and an empty `web-egress` artifact upload (a warning only).
1. R2. Finding check: new — shared collector.
2. R3. Finding check: new — shared workflow.
3. No repo-specific action supported. Finding check: new — no defect seen in this repo's runs.

## Metrics Appendix

**Data gaps**
- The run-logs directory was not mounted, so no deep-dive logs were read.
- `success_sample_rate` is 0.07.
- Many `log_summary` entries are truncated (by 33k to 601k characters).
- 782 runs are "other" (mostly skipped).
- `analysis/recommendation-processing-report.md` was readable.
- Repositories failed or truncated: none.

**Runs**

| Repo | Runs | Success | Fail | Cancelled | Other | p50 s | p95 s |
|---|---|---|---|---|---|---|---|
| coding-workflows | 456 | 170 | 1 | 23 | 262 | 8 | 1686 |
| multi-user-ai-agent | 346 | 108 | 1 | 1 | 236 | 1 | 407 |
| tele-funtoken-msg-scoring | 323 | 103 | 2 | 2 | 216 | 2 | 743 |
| binance-blessings | 83 | 49 | 0 | 0 | 34 | 21 | 603 |
| fun-token-multi-chain | 44 | 32 | 0 | 0 | 12 | 118 | 354 |
| fbc_shutdown | 35 | 27 | 0 | 0 | 8 | 83 | 351 |
| mongo-explorer | 34 | 27 | 0 | 0 | 7 | 123 | 234 |
| bitsafe.io | 34 | 27 | 0 | 0 | 7 | 119 | 309 |
| **Total** | 1355 | 543 | 4 | 26 | 782 | 8 | 909 |

**Tokens and cost**

| Metric | Value |
|---|---|
| Claude calls / cost | 49 / $83.26 (implement $37.90, review_autofix $35.30, orchestrate_poll $8.17, orchestrate $1.02, clarify $0.87) |
| Claude input / output tokens | 1,010 / 727,138 |
| Claude cache read / write / hit rate | 92,848,169 / 7,233,081 / 0.928 |
| OpenRouter calls (usage available) | 16 (15) |
| OpenRouter prompt / completion / total tokens | 1,013,044 / 78,492 / 14,263,519 |
| OpenRouter cache read / write | 11,891,373 / 1,281,127 |
| `cache_hit_rate` (run-level, where present) | 0.685–0.891; coverage 0.9375, usage_available 0.838 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 11,000 / 6,250,900 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Codex calls | 0 |

**GH API**

| Run | Workflow | Calls | Paginated | Remaining | Top call site |
|---|---|---|---|---|---|
| 53181219600 | tele poller | 87 | 11 | 1,943 | process_tracking:70 |
| 53181162973 | multi-user poller | 79 | 4 | 3,380 | process_tracking:63 |
| 53181148600 | fun-token poller | 58 | 5 | 2,181 | process_tracking:40 |
| 53180891834 | review sweep | 32 | 13 | 2,584 | sweep_enumerate:17 |
| 53181375785 / 53181028986 / 53181117290 / 53180995374 | idle pollers | 25–27 | 3 | 2,155–2,341 | unblock_scan:6 |
| 53181116078 | check triage | 7 | 1 | 3,456 | collect_triage:7 |

No 429 or secondary rate-limit events.

**Semble / Serena / MCP**

| Metric | Value |
|---|---|
| Semble queries / bytes / sources / static_dup_bytes | 0 / 0 / 0 / 0 |
| Semble fallbacks | 20 (contract-test 16 in CI, lazy-bootstrap-failed 4 in review_autofix) |
| Semble runtime fallback rate | 4 of 4 bootstraps (100%), target `reviewer-context` |
| Semble bootstraps (failed / unused / total ms) | 4 (4 / 4 / 39,702); stage `install_unavailable` ×4 |
| Serena queries / response bytes / tool calls / fallbacks | 0 / 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena | 0 | 0 | 0 |
| Semble (bootstrap) | 0 | 4 | 0 |

Other MCP servers observed: none.

**Reviewer findings:** 4 runs with lines, 4 reviewers (claude-opus-5.5, claude-sonnet-5.5, gpt-6-luna, glm-5.3-flash), 25 findings raised, 0 lone. There was one reviewer `memory_limit` (glm-5.3-flash, 53165748832). Four runs are too small a sample to act on.

**Findings check**

| Status | Count |
|---|---|
| new | 6 (S1, S2, R1, R2, R3, R4; C1/C2 and the Pipeline item cross-reference these) |
| recurring | 1 (M1) |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 4 (prompt-tier budget gate already early and parallel, so the 53164535266 failure is the gate working; Semble contract-test/runtime split; reviewer `memory_limit` attribution, PR 11945; force-tick `stderr_category`, PR 11909) |
| dropped: previously decided | 11 (CI queue and re-sharding; hosted-runner queue waits; poller `process_tracking` calls; poller `SEMBLE_AVAILABLE=false` under lazy mode; memory push `non_fast_forward` contention; prompt-cache layout for review and clarify; bounding the auto-merge wait, where the 12-30 S1 step 2 rejection stands because 53173848667's wait ended `ci_state=success`; `ZOMBIE_RUN_REAPER` for the 599-hour stale runs; consumer lint `repo-tests` duration and the consumer ruff failure 53175013521; `cancelled_before_first_step` diagnostics; Semble bootstrap time and index cache) |

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 4 of 112 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 4 | 6 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 4 | 6 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 4 | 6 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 7 | 0 | 0 | 0 |
