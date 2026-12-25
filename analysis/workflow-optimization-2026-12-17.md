<!-- workflow-log-analysis: window_start=2026-12-16T05:40:10Z window_end=2026-12-17T13:13:29Z run=50057260508 -->
## Executive Summary

- **Data gaps, read these first.** The coverage data lists `shubhodeep1/coding-workflows` and `shubhodeep1/tele-funtoken-msg-scoring` as **truncated**: only part of their runs are listed (1,000 each, `page_limit_reached: true`). No repository failed. Five tele-funtoken log archives returned 404 (50051612135, 50040573837, 50029893701, 50019078248, 50009211797). The prompt names `/home/runner/work/_temp/workflow-log-output` as the run-logs folder, but it **does not exist in this sandbox**. Every deep-dive below therefore rests on `analysis_context.json` and the `log_summary` fields. Confidence: high.
- **The Claude-engine LOG_ANALYSIS pass still gets no run logs (Reliability 1).** The folder is missing again, as it was in the 2026-12-16 report. Only the codex path passes `--include "${RUN_LOGS_DIR}"` (`.github/workflows/workflow-log-analysis.yml:1904`). The Claude call at `:2012-2013` sets no `AI_ENGINE_INCLUDE_PATHS`. As a result, the 3 CI failures, the 2 review failures and the 6 dependency-audit failures in this window have no readable cause. Estimated impact: about 11 failures in this window become diagnosable. Confidence: high.
- **Memory retrieval calls a model before it checks whether any record exists (Cost 1).** 5 of 6 `retrieve` operations used `keyword_method=llm` and returned 0 records at a constant 195 estimated tokens: 50042087106, 50042068311, 50042072735, 50042130116 and 50018905080. `retrieve_memory_context` runs `_extract_keywords` at `scripts/ai_memory_lib.py:2592`, before it loads records at `:2613-2621`. Estimated impact: one keyword-extraction model call saved per empty-store retrieve. Confidence: medium. The window shows no `records_considered` values.
- **Memory push retries came close to the cap during a 10-run review burst (AI Memory 1).** tele-funtoken started 10 AI Review runs between 11:26:58 and 11:27:21 (50042065663 through 50042130116). Their memory pushes needed 13, 9, 6 and 1 retries against the default budget of 16 (`scripts/ai_memory_lib.py:3604`). That leaves 3 attempts of headroom before memory writes fail open. Estimated impact: avoids silent memory-write loss in the next larger burst. Confidence: medium.
- **Approved PR #11297 stays parked and nothing escalates it (Orchestrator 1).** The 2026-12-16 window showed it as `approved_head_final_ci_failed` with `used=1 max=2`. This window it shows `reason=failed_ci_outside_window used=0 max=2` (sweep 50058689888). The gate fails closed by design (`scripts/review_sweep_head_gate.sh:495-499`), but the skip at `review_autofix_sweep.yml:1161` only counts the PR. Estimated impact: removes an indefinite stall that would otherwise need a person. Confidence: medium.
- **Runner saturation is still the main source of latency, and CI drives it.** CI used 273,308 of the 299,117 sampled runner slot-seconds (91.4%), at about 46 jobs per run. CI runner wait is p50 5,321 s. Control-plane jobs wait 100-200 s for 1-15 s of work. Fan-out is already capped (`max-parallel` 16, #10580), and re-sharding and pacing were rejected earlier, so this report proposes no new CI change (see Speed). Confidence: high on the measurement.
- Claude spend in the window was $51.71. review_autofix accounts for $38.57 (75%). One coding-workflows review, 50057057891, cost $14.49 with `claude_cache_hit_rate` 0.576, against 0.94 for the tele-funtoken reviews. Confidence: medium. The per-call breakdown is not visible without logs.

## Speed Optimizations

The dominant bottleneck is runner-queue time, not compute.

| Signal | Value |
|---|---|
| Sampled slot-seconds by family | ci 273,308 (91.4%), orchestrate_poll 17,130, review_autofix 3,267, security_dependency_audit 2,713, cancel_on_pr_close 1,891 |
| Jobs per run | ci 45.75 (366 / 8); review_autofix 10; security_dependency_audit 9; orchestrate_poll 3 |
| Runner wait p50 / p95 (s) | ci 5,321 / 7,111; security_dependency_audit 965 / 1,602; review_autofix 115 / 217; cancel_on_pr_close 112 / 124; copilot 62 / 598 |

The CI runner-wait figure may include `needs:` dependency time. That is an inference: `_runner_wait_from_jobs` (`scripts/collect_workflow_logs.py:1080-1110`) uses job `started_at - created_at`.

Control-plane examples from `log_summary`:
- lint_exception_handling 50060069628: 164 s queued out of 180 s.
- workflow_integrity 50058382488: about 100 s queued out of 123 s.
- cancel_on_pr_close 50060659621: about 106 s queued out of 125 s.
- review gate 50059188353: about 3 min 21 s queued.
- runner_scaler_health_probe 50058491864: about 3 min queued for a 6 s probe.

**No new critical-path change is recommended.** The available levers are already in place or were decided earlier:
- `max-parallel: ${{ fromJSON(vars.CI_SYSTEM_PYTHON_MAX_PARALLEL || '16') }}` is in `.github/workflows/ci.yml:2791` (#10580).
- CI re-sharding was rejected (processing report line 2004).
- Review-burst pacing was rejected (line 2173).
- The comment-router fan-in was rejected as needing its own plan (line 2390).
- The tiny lint gate is consumer-owned. No `Lint - exception handling` workflow exists in this repository.

1. **(Micro-optimization) Skip LLM keyword extraction when the memory store has nothing to rank.** This is the same change as Cost 1 and is counted once. It removes one model round-trip from the review gate and pre-implement path for each empty-store retrieve. Estimated saving: a few seconds per affected run. Risk: low.
   - Finding check: new — the retrieval short-circuit was labelled `VALID-BUT-RISKY` (processing report line 611), which is not a decision against it. The cause is present: keywords are extracted at `scripts/ai_memory_lib.py:2592`, before records load at `:2613-2621`.

## Cost Optimizations

Spend in the window:
- **Claude:** $51.71 over 39 calls and 454 turns. review_autofix $38.57, implement $6.86, plan $3.88, clarify $1.93, unblock judge $0.47.
- **OpenRouter:** 35,059,798 tokens over 20 calls, all from review_autofix. Prompt 3,034,593; completion 204,428; cache read 29,281,037; cache write 2,539,740.
- **Codex:** 0 calls.

1. **Skip the LLM keyword-extraction call when no record or lesson could match.**
   - **Evidence:** 5 of 6 retrieves (listed in the Executive Summary) used `keyword_method=llm` and returned 0 records at 195 tokens each. The single hit used `plain` (implement 49956070352, 1 record, 446 tokens).
   - **Root cause:** `retrieve_memory_context` calls `_extract_keywords(issue_title, issue_body, api_key=api_key)` at `scripts/ai_memory_lib.py:2592`. Active records and issue candidates are loaded only afterwards, at `:2613-2621`, and that loading does not depend on the keywords.
   - **Exact change:** move the record loading above the keyword step. When `records` is empty and the lessons store is empty, set `keywords, keyword_method = set(), "none"`. The collector already counts `"none"`. Selection is unchanged: with no records and no lessons the result is 0 selected either way.
     ```python
     records = _collect_retrievable_records(memory_root, issue_number)  # existing loop at :2613-2621, moved up
     if not records and not _lessons_present(memory_root):
         keywords, keyword_method = set(), "none"
     else:
         keywords, keyword_method = _extract_keywords(issue_title, issue_body, api_key=api_key)
     ```
   - **Estimated savings:** one keyword-extraction model call per empty-store retrieve. That was up to 5 calls in this window, and about 1 per review run in tele-funtoken.
   - **Quality risk:** none when the store is empty. When records exist the path is unchanged.
   - Finding check: new — `VALID-BUT-RISKY` "AI-memory retrieval short-circuit" (processing report line 611) is not a decision against it. The cause is present at `ai_memory_lib.py:2592`.

2. **Pilot reviewer risk tiering in tele-funtoken (low confidence).**
   - **Evidence:** across 3 counted review runs, 41 of 43 reviewer findings were shared.
     - `anthropic/claude-opus-5.5`: 14 of 16 shared.
     - `openai/gpt-6-luna`: 13 of 13 shared.
     - `z-ai/glm-5.3-flash`: 14 of 14 shared.
     - The only 2 lone findings came from opus: 0 accepted, 1 rejected (PR 6758 in 50042087106; PR 6776 in 50042130116).
     - Each tele-funtoken review used 6.2M-11.3M OpenRouter tokens (50042130116, 50042068311, 50042087106).
   - **Root cause:** `REVIEWER_RISK_TIER_ENABLED` defaults to `'0'` (`.github/workflows/review_autofix.yml:227`). Only PRs of 50 LOC or fewer get the lite tier (`REVIEW_TIER_LITE_MAX_LOC`, `:223`).
   - **Exact change:** set the repository variable `REVIEWER_RISK_TIER_ENABLED=1` in tele-funtoken only, for one week. Then compare `reviewer_findings` lone-accepted counts and OpenRouter tokens per run.
   - **Estimated savings:** if one reviewer slot is dropped on low-risk PRs, up to about 30% of review OpenRouter tokens on those PRs. That is an inference.
   - **Quality risk:** medium. With 3 runs the sample is too small to prove that the third reviewer is redundant on high-risk PRs, so keep the default elsewhere.
   - Finding check: new — "reviewer-tier right-sizing" was labelled `VALID-BUT-RISKY` (processing report line 601), not rejected. The default is still `'0'`.

**Semble and Serena:**
- **Semble:** 7 queries and 271,836 logged bytes, about 38.8 KB per query, from 61 sources. `static_dup_bytes` is 0 and `echo_lines_dropped` is 0. 6 bootstraps took 318,709 ms in total, about 53.1 s each, with 0 failed and 0 unused.
  - Semble is adding bounded context with no duplicate bytes, so it is not padding the prompts.
  - The roughly 53 s bootstrap sits on each review's critical path. The index-cache remedy was rejected as unsafe deserialization (processing report lines 2299 and 2329).
- **Serena:** no calls (`SERENA_ENABLED: false`).

## Reliability Improvements

| Family | Failures | Rate | Note |
|---|---|---|---|
| copilot_pull_request_reviewer | 10 / 12 | 83% | Not an owned workflow; decided earlier |
| security_dependency_audit (fun-token-multi-chain) | 6 / 6 | 100% | Decided earlier |
| ci (coding-workflows) | 3 / 78 | 3.8% | No logs |
| security_codeql | 1 / 14 | 7.1% | 49972409777, not selected for logs |
| review_autofix | 2 / 506 | 0.4% | See below |

The two review_autofix failures:
- 50042087106: `RESOLVER_TERMINAL exit_class=scope rc=1 attempts=0 fp_tier=strict` on PR 6758, after spending $9.07 on Claude and 11.3M OpenRouter tokens.
- 49974179628: failed at `Checkout PR head branch`; not selected for logs.

1. **Pass the staged run-logs folder to the Claude LOG_ANALYSIS call, and log whether it was passed.**
   - **Failure evidence:** this run's `/home/runner/work/_temp/workflow-log-output` is absent. That makes the CI failures unattributable: 50000315586 at `tests-system-python (16)` after 8,137 s, 50012144714 at `tests-main-delta-shards (4)`, and 49993426803 at `tests-main-delta`. The resolver-scope review failure 50042087106 is unattributable for the same reason. The 2026-12-16 report recorded the same gap.
   - **Root cause (config):** the step validates `RUN_LOGS_DIR`, may bound it, and builds `wla_run_logs_include_args=(--include "${RUN_LOGS_DIR}")` for codex (`.github/workflows/workflow-log-analysis.yml:1876-1910`). The Claude branch calls `claude_run_selected` with no include path (`:2012-2013`). `scripts/ai_engine.sh` only mounts the newline-separated paths listed in `AI_ENGINE_INCLUDE_PATHS` (`:161-162`, `:1144-1146`).
   - **Exact fix:**
     ```bash
     AI_ENGINE_INCLUDE_PATHS="${RUN_LOGS_DIR:-}" \
     AI_ENGINE_MODEL_HINT="${WORKFLOW_EDITOR_MODEL}" AI_ENGINE_EFFORT_HINT="" \
       claude_run_selected LOG_ANALYSIS "${CODEX_PROMPT_FILE}" "${REPORT_FILE}" "${PWD}" -- wla_codex_analyze
     ```
     Also add one `WLA_RUN_LOGS engine=claude included=<true|false>` line next to the existing `::warning::workflow-log-output ...` lines.
   - **Expected impact:** every failure in the deep-dive set gets a readable cause, about 11 runs in this window.
   - **Rollback / fail-open:** an empty `RUN_LOGS_DIR` passes an empty list, which is today's behaviour. `ai_engine.sh:467-487` already refuses an include path that overlaps the pool store.
   - Finding check: new — 2026-12-16 Reliability 1 has no verdict in `analysis/recommendation-processing-report.md` yet. The cause is present at `workflow-log-analysis.yml:2012-2013`.

**Observations, with no change proposed:**
- **Resolver scope failure 50042087106.** `attempts=0` means the scope class fired before any model attempt. Unblock judge 50058760953 is holding issue #6783 on `pr_on_branch ref=6758@main`, so this failure also blocks another item. One instance does not meet the evidence bar of the rejected same-head breaker (processing report line 2305). It is counted under "dropped: previously decided".
- **Semble runtime fallbacks.** The 2 fallbacks in implement 49956070352 come from the path that PR 11173 gates. That change is still an unreleased fragment (`changelog.d/wfopt-2026-12-11-semble-implement-gate.md`), and the consumers run v1.48.0 (`c4b4d6c6`). The 40 contract-test fallbacks are healthy fail-open behaviour; all come from CI runs, 4 per run.
- **Data health:** `BREAK_GLASS` 0 and `CONTEXT_BUDGET_WARN` 0 across 122 wall-clock samples. There is no policy or prompt-size pressure.

## AI Memory Health

Telemetry is present in 7 run rows: 6 with `retrieve`, plus issue_pr_status 50060659623.

| Metric | Value |
|---|---|
| `retrieve` ops | 6 |
| Hit rate (`records_selected > 0`) | 1 / 6 (16.7%); the only hit was implement 49956070352 |
| Average `estimated_tokens` | about 237 (5 × 195 + 446); budget not visible without logs |
| `keyword_method` | llm 5, plain 1, none 0 |
| `fail_open` | 1 (issue_pr_status 50060659623, `ops=1`, `retrieve=0`) |
| `disabled` / `unavailable` | 0 / 0 |
| `push_retries_max` by run | 13 (50042068311), 9 (50042072735), 6 (50042087106), 1 (50042130116), 0 elsewhere |

The identical 195-token estimate on every zero-hit retrieve points to a fixed empty-result envelope and probably an empty store. That is an inference, and Cost 1 targets it.

1. **Give the review workflow more memory-push budget for dispatch bursts.**
   - **Evidence:** the 13-retry push (50042068311) belongs to the 10-review burst described in the Executive Summary. Pushes contend on the single `ai-memory` ref.
   - **Root cause:** the comment at `scripts/ai_memory_lib.py:3598-3610` sizes the budget (16, full-jitter backoff from 0.5 s up to an 8.0 s cap) to outlast about 2 minutes of foreign commits. Ten concurrent review writers used up to 14 of 17 attempts.
   - **Exact change:** set `AI_MEMORY_PUSH_RETRIES: ${{ vars.AI_MEMORY_PUSH_RETRIES || '24' }}` in the top-level `env:` of `.github/workflows/review_autofix.yml`. The bursty family is the only caller affected. `scripts/review_apply_fixes.sh:483`, `review_consolidate.sh:146` and `review_rb_judge.sh:680` already read the variable. The default it falls back to elsewhere stays 16.
   - **Expected impact:** headroom grows from 3 to 11 attempts. The worst-case extra job tail is about 8 × 8 s, and it occurs only under contention.
   - **Fail-open:** unchanged. A push that runs out of budget still fails open.
   - Finding check: new — retry telemetry was applied (#8726, processing report lines 1797 and 1880). Merging writes was rejected (line 1745), and this change does not merge them. No verdict covers the budget size under bursts.

## GH API Call Audit

| Run | Signal |
|---|---|
| Review autofix sweep 50058689888 (coding-workflows) | `GH_PAT_BUDGET remaining=4570 used_in_job=108 calls_in_job=130 paginated_in_job=31`; `GH_PAT_STEP_CALLS top=__run_6:95,__run_3:22,...` |
| Post-merge validate dispatch 50057712082 (tele-funtoken) | `remaining=4738 calls_in_job=1` |
| cancel_on_pr_close 50060659621 / 50057711943 | `active_listing_calls=0 file_list_fetches=0` |
| workflow_integrity runs | 1 `statuses` POST each |

No 429 or secondary rate-limit event appears in any visible log. The repository's §14 hygiene is holding: the cancel-on-close listing makes 0 calls, and there is an empty-batch guard (processing report line 2306).

1. **Give the sweep's main step an `id:` so `GH_PAT_STEP_CALLS` names it.**
   - **Evidence:** the anonymous step `__run_6` made 95 of the 130 calls, about 4 per candidate (`candidates=24`).
   - **Change:** add an `id:` to that step in `.github/workflows/review_autofix_sweep.yml`, and only then decide whether the per-candidate reads can be folded into one aliased GraphQL batch, the same pattern as `_fetch_linked_pr_status_graphql`.
   - **Estimated reduction:** if batched, about 70-90 calls per sweep tick. Rate-limit risk is low today (4,570 remaining).
   - Finding check: new — the 2026-12-14 report raised step ids (its GH API item, `__run_6:128`), and that report has no verdict yet. The step still has no id.

## Prompt Cache & Memory System

| Scope | `cache_hit_rate` (OpenRouter) | `claude_cache_hit_rate` | Claude cache read / write |
|---|---|---|---|
| All (coverage 1.0) | 0.840072 | 0.906028 | 42,228,907 / 4,379,233 |
| tele-funtoken | 0.872499 | 0.939145 | 34,410,743 / 2,229,245 |
| coding-workflows | 0.722298 | 0.784302 | 7,818,164 / 2,149,988 |
| review_autofix | 0.840072 | 0.897665 | 29,294,536 / 3,339,167 |
| plan / implement / clarify | n/a | 0.955 / 0.925 / 0.791 | — |

**Where the cache writes concentrate.** coding-workflows review 50057057891 wrote 1,721,524 cache tokens and read 2,337,808 (hit 0.576) over 8 calls and 24 turns, for $14.49. That one run is 80% of coding-workflows' cache writes and 71% of its Claude spend. tele-funtoken review 50042068311 cost $10.00 over 128 turns. Per turn that is about $0.60 against about $0.078.

The likely cause is several short calls, about 3 turns each, that each write a fresh prefix of about 215k tokens which is reused once at most. That is an inference: the per-call `cacheCreationInputTokens` lines are in the logs this pass could not read (Reliability 1). The clarify run 50057791194 (hit 0.287, $0.74) shows the same pattern at small scale.

No change is proposed until Reliability 1 makes the per-call usage readable. After that, compare the system prompt and first-message prefixes across the 8 calls.

The memory system is covered under AI Memory Health. Retrieval rarely selects anything, and fail-open behaved correctly in the single `fail_open` event.

## Orchestrator Health

**Merge lease (tele-funtoken):**
- PR #6785 hold went from `hold_s=1028` (50057711943, 12:56) to `hold_s=1999` (50060659621, 13:12).
- PR #6769 hold went from 847 to 1,818.
- Both show `holders=2`, `MERGE_LEASE_HOLDER_REDISPATCH outcome=skipped reason=runs_active`.
- `AUTOFIX_AUTO_MERGE_CHECKS pr=6769 outcome=timeout waited_s=0 pending=1 ci_state=disabled` is the close path's zero-budget probe (`scripts/pr_checks_lib.sh:2632-2634`), not a real timeout.

**Sweep (coding-workflows 50058689888):**
- `candidates=24 dispatched=4 skipped_merge_lease_wait=13 skipped_verdict_wait=5`.
- Lease waits are the dominant stall signal.
- `VERDICT_WAIT_SKIP reason=final_ci_merge_pending` for #11295, #11175, #11091 and #11008. #11175's delta CI 50012144714 failed earlier in the window.

**Unblock judge:**
- #11117 is held on `workflow_run test-and-mark-stable.yml@main`.
- #6783 is held on `pr_on_branch 6758@main`, which waits on the failed review 50042087106.
- fun-token #945 was escalated to an operator (`BSC_FUNOFT_ACTIVATION_UNSET_OPERATOR_STEP`).

**Claude pool:** account TEAM3 rose from five_hour 0.85 to 0.95 (`allowed_warning`), above the standard gate of 0.85. 12 of 13 accounts remain selectable.

1. **Hand an approved head whose final-CI failure is outside the window to the existing unblock judge instead of counting it and moving on.**
   - **Evidence:** #11297 was skipped on 2026-12-16 with `repair_finished used=1 max=2`. In this window it is skipped with `failed_ci_outside_window used=0 max=2` and then `AUTOFIX_SWEEP_SKIP reason=approved_head_final_ci_failed` (50058689888).
   - **Root cause:** once the failure is older than `SWEEP_REVIEW_ROUND_WINDOW_HOURS`, the gate fails closed (`scripts/review_sweep_head_gate.sh:495-499`). The sweep only increments `skipped_approved_final_ci_failed` (`.github/workflows/review_autofix_sweep.yml:1161-1163`). No later automation owns the PR.
   - **Change:** in that branch, when `final_ci_repair_a` is `failed_ci_outside_window`, enqueue the PR for the existing unblock-judge dispatch, at most once per head SHA, with a `kind=pr stop=final_ci_failed` hold. Keep the fail-closed repair decision unchanged.
   - **Impact:** removes an indefinite human-wait. There are no extra CI dispatches, which matters under §26.
   - **Indicator to track:** count of `failed_ci_outside_window` per sweep.
   - Finding check: new — `analysis/recommendation-processing-report.md` has no verdict on `failed_ci_outside_window` or `approved_head_final_ci_failed`. The skip path is unchanged on this ref.

## Pipeline Flow Bottlenecks

| Stage | p50 / p95 (s) | Queue | Compute | Retry / merge overhead |
|---|---|---|---|---|
| clarify | 1 / 310.6 (201 of 225 runs are no-op "other") | 9-37 s (50057056796, 50057791194) | 4-5 min | none visible |
| plan | 2 / 719.75 | 43 s (50057843322) | about 9.5 min, $3.88 | none |
| implement | 2 / 1,150.75 | 150 s (50057613432) | about 16 min | memory push 1 attempt |
| review_autofix | 216.5 / 2,632.5 | p50 115 / p95 217 | 1,865-3,271 s in the 11:27 burst | resolver scope failure 50042087106 (2,223 s lost) |
| CI | 587.5 / 8,086 | p50 5,321 | 32-leg system-python matrix plus about 14 other jobs | cancelled-superseded runs: #11393 ×3 (49990712000, 50021629274, 50011039455) |
| merge | — | lease holds 1,818-1,999 s | — | 13 of 24 sweep candidates waiting on the lease |

Fixes ordered by end-to-end impact:
1. **Reliability 1.** Makes the 2-hour CI and review failures diagnosable.
2. **Orchestrator 1.** Removes the parked-PR stall.
3. **AI Memory 1.** Protects memory writes during review bursts.
4. **Cost 1.** Saves a model call per empty-store retrieve.

No-op fan-out remains large: check_failure_triage 315 of 318 runs, orchestrate_clarify_respond 191/196, implement 183/196, plan 171/196, workflow_failure_heal 201/210. Its remedy, the comment router, was rejected as needing its own plan (processing report line 2390).

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Bottlenecks:** CI, with wall p50 about 7,969 s (10 samples) and runner wait p50 5,321 s. Review queue waits of 69 s to 3 min (50057057891).
- **Failure modes:** 7 of 1,000 runs (truncated):
  - CI ×3: 50000315586, 50012144714, 49993426803.
  - Copilot ×4: 49991917255, 50011570249, 50013396171, 50021600497.
- **Cost drivers:** $20.30 Claude spend, $14.49 of it from review 50057057891 (hit 0.576). 7.56M OpenRouter tokens.
- **Actions:**
  1. Reliability 1, so the CI failures get a cause. Finding check: new — same as Reliability 1 (counted once).
  2. Orchestrator 1 (#11297). Finding check: new — same as Orchestrator 1 (counted once).
  3. GH API 1 (sweep step id). Finding check: new — same as GH API 1 (counted once).

### shubhodeep1/tele-funtoken-msg-scoring
- **Bottlenecks:** a burst of 10 reviews at 11:27, each running 1,865-3,271 s. Lease holds up to 1,999 s. Control-plane queue waits of 28-164 s.
- **Failure modes:** 8 of 1,000 runs (truncated):
  - Copilot ×6.
  - Review ×2: 50042087106 (resolver scope) and 49974179628 (checkout).
  - 5 log archives missing (404).
- **Cost drivers:** $31.41 Claude spend, $24.08 of it in three reviews. 27.5M OpenRouter tokens.
- **Actions:**
  1. AI Memory 1 (push budget). Finding check: new — same as AI Memory 1 (counted once).
  2. Cost 1 (skip LLM keywords on an empty store). Finding check: new — same as Cost 1 (counted once).
  3. Cost 2 (risk-tier pilot). Finding check: new — same as Cost 2 (counted once).

### shubhodeep1/fun-token-multi-chain
- **Bottlenecks:** Security Dependency Audit (p50 1,235 s, runner wait p50 965 s, 9 jobs per run).
- **Failure modes:** 6 of 6 dependency-audit gate failures (frontend, session-server, price-keeper), plus CodeQL 49972409777. These are consumer-owned and were decided earlier.
- **Cost drivers:** no Claude or OpenRouter spend recorded.
- **Actions:**
  1. Reliability 1, so the review runs here (for example 50042112458) become diagnosable. Finding check: new — same as Reliability 1 (counted once).

### shubhodeep1/binance-blessings
- 292 runs, 0 failures, p50 / p95 237.5 / 924.5 s. The poller (50058958583) ran 663 s, including about 100 s of queue.
- **Actions:**
  1. Reliability 1, the shared fix. Finding check: new — same as Reliability 1 (counted once).

### shubhodeep1/bitsafe.io
- 200 runs, 0 failures, p50 / p95 274.5 / 402.05 s. The poller (50059169180) queued about 98 s.
- **Actions:**
  1. Reliability 1, the shared fix. Finding check: new — same as Reliability 1 (counted once).

### shubhodeep1/fbc_shutdown
- 188 runs, 0 failures, p50 / p95 231 / 318.45 s.
- **Actions:**
  1. Reliability 1, the shared fix. Finding check: new — same as Reliability 1 (counted once).

### shubhodeep1/mongo-explorer
- 187 runs, 0 failures, p50 / p95 247 / 378.3 s. The poller (50060053495) queued about 115 s.
- **Actions:**
  1. Reliability 1, the shared fix. Finding check: new — same as Reliability 1 (counted once).

### shubhodeep1/multi-user-ai-agent
- 188 runs, 0 failures, p50 / p95 332 / 473.05 s.
- **Actions:**
  1. Reliability 1, the shared fix. Finding check: new — same as Reliability 1 (counted once).

## Metrics Appendix

**Runs**

| Repo | Runs | Success | Fail (rate) | Cancelled | Other | p50 / p95 (s) |
|---|---|---|---|---|---|---|
| coding-workflows (truncated) | 1,000 | 409 | 7 (0.7%) | 25 | 559 | 9 / 1,725.65 |
| tele-funtoken-msg-scoring (truncated) | 1,000 | 446 | 8 (0.8%) | 20 | 526 | 10 / 1,639.55 |
| fun-token-multi-chain | 539 | 336 | 7 (1.3%) | 2 | 194 | 135 / 1,056.7 |
| binance-blessings | 292 | 207 | 0 | 2 | 83 | 237.5 / 924.5 |
| bitsafe.io | 200 | 187 | 0 | 1 | 12 | 274.5 / 402.05 |
| fbc_shutdown | 188 | 187 | 0 | 1 | 0 | 231 / 318.45 |
| mongo-explorer | 187 | 186 | 0 | 1 | 0 | 247 / 378.3 |
| multi-user-ai-agent | 188 | 187 | 0 | 1 | 0 | 332 / 473.05 |
| **Total** | 3,594 | 2,145 | 22 (0.6%; 1.0% excluding "other") | 53 | 1,374 | 121 / 1,281 |

**Tokens, cache and telemetry**

| Metric | Value |
|---|---|
| `or_calls` (usage available / unavailable) | 20 (20 / 0) |
| OpenRouter prompt / completion / total | 3,034,593 / 204,428 / 35,059,798 |
| OpenRouter cache read / write | 29,281,037 / 2,539,740 |
| `cache_hit_rate` / coverage | 0.840072 / 1.0 |
| Claude calls / turns / cost | 39 / 454 / $51.706777 |
| Claude input / output / cache read / cache write | 688 / 315,860 / 42,228,907 / 4,379,233 |
| `claude_cache_hit_rate` | 0.906028 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 122 samples) | 10,500 / 9,212,340 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 12 samples) | 611,000 / 3,271,000 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (ci, 10 samples) | 7,968,500 / 10,850,970 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Reviewer findings | 506 review runs; 4 with lines; 1 unavailable run (50018905080, `consolidator_missing` ×2) |

**GH API:** the lowest `remaining` observed was 4,570 (50058689888). No 429s. See the GH API Call Audit for per-step counts.

**Semble and Serena**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 7 / 271,836 (about 38.8 KB per query); tele-funtoken 5 / 196,682, coding-workflows 2 / 75,154 |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 61 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 6 / 0 / 0 / 318,709 (about 53.1 s each) |
| `semble_fallbacks` (contract-test / runtime) | 42 (40 / 2). Contract-test: CI runs, 4 each (for example 49990840777, 50000315586). Runtime: implement 49956070352 |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count |
|---|---|
| new | 6 (Reliability 1, Cost 1, Cost 2, AI Memory 1, GH API 1, Orchestrator 1) |
| recurring | 0 |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 2: the Semble implement runtime fallback is gated by PR 11173 (merged, not yet released to consumers); contract-test vs runtime Semble classification is already implemented |
| dropped: previously decided | 10: Copilot reviewer failures (report lines 550, 2339); fun-token dependency audit (2335, 2403); poller `SEMBLE_AVAILABLE=false` under lazy mode (2403); Semble index cache restore (2299, 2329); review-burst pacing (2173); CI re-sharding (2004); runner-queue logging (1858); merging memory writes (1745); comment-router fan-in (2390); resolver same-head breaker (2305, n=1) |

**Data gaps**
- The run-logs directory `/home/runner/work/_temp/workflow-log-output` is absent from the sandbox (Reliability 1). All deep-dive evidence comes from `analysis_context.json` and `log_summary`.
- Five tele-funtoken log archives returned 404.
- coding-workflows and tele-funtoken are truncated at 1,000 runs (`page_limit_reached: true`). The success sample rate is 0.07.
- Most `log_summary` entries note heavy truncation (for example, about 1.97M characters for 50057057891).
- Per-call Claude cache usage and `records_considered` are not visible.
- `analysis/recommendation-processing-report.md` was readable. The 2026-12-08, 12-08-3, 12-11-2, 12-14 and 12-16 reports have no verdicts yet.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 4 of 506 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 1.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 3 | 16 | 2 | 1 | 0 |
| `openai/gpt-6-luna` | 3 | 13 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 3 | 14 | 0 | 0 | 0 |
