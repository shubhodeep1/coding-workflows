<!-- workflow-log-analysis: window_start=2026-12-11T14:14:54Z window_end=2026-12-11T20:53:25Z run=48873103235 -->
## Executive Summary

- **Data gaps (read first).** No repository failed collection and none was truncated (`repositories_failed` and `repositories_truncated` are both empty, and `page_limit_reached=false`). The run-logs folder `/home/runner/work/_temp/workflow-log-output` does not exist in this sandbox, so nothing in `errors/`, `slow/` or `recent/` could be read. Seven of the selected log archives returned HTTP 404: 6 in mongo-explorer and 1 in fbc_shutdown. Not one of the 18 failures left out of log selection carries a `log_summary`. Everything below rests on `analysis_context.json`, the `log_summary` fields and the current code. The window runs from about 2026-12-11T14:18Z to 20:54Z. Confidence: high.
- **The biggest problem is that failure causes are logged but never reach the report.** The pipeline already writes cause lines: `VALIDATION_FAILURE_SUMMARY`, `REVIEWER_ATTEMPT_RESULT failure_class=` and `REVIEW_HEAD_CHECKOUT outcome=failed`. The collector never puts them into the failure row. As a result none of this window's 7 validate failures and 3 review failures has a cause, even though the logs for 6 of them were downloaded (48846949157, 48808691126, 48833096914, 48837240862, 48831124827, 48853719773).
  - **Fix (R1):** a collector parser plus a passthrough in `_normalized_run_view`.
  - **Impact:** about 10 failures per window become triageable without logs. Confidence: high.
- **Two selection rules hide real failures.**
  - The log collector spent 7 deep-dive slots on 0-second `tier1-*` runs that returned 404 (R3).
  - The summariser picks its 100 runs newest-first, so all 100 went to runs from about 20:23–20:54Z. That left out the 3,504 s review failure 48817295766 and validate failures 48823012760 and 48812314503 (R2).
  - Reordering both lists costs no API calls and should roughly double the failure evidence per window (inference). Confidence: high.
- **Validate is the costliest loop.** 7 of 10 runs failed (70%), all in tele-funtoken-msg-scoring at `validate / validate → Enforce validation outcome`. That is about 6.9 h of runner time (24,949 s). All $4.78 of validate's Claude spend went to the failed runs. Three tracking issues failed twice each (6092, 6376, 6380), and the enforce step prints only `Validation did not pass.`
  - **Fix (O1):** one log line carrying status, tracking issue and the validated head, so a re-validation of an unchanged head is visible. Confidence: medium.
- **A fix from 2026-11-28 is still not running in the consumer repos.** The empty-batch GraphQL guard is on this ref (`cancel_on_pr_close.yml:254`), but six consumers pinned to `be4bc906` (v1.47.10) still fail the call 5 out of 5 times with `Field must have selections`. The affected runs are 48869108100, 48869236247, 48869462230, 48869542088, 48869549474 and 48869633014.
  - Each tick wastes about 20 s and 5 GraphQL calls per consumer, and logs a false `##[error]`.
  - **Fix (R4):** confirm the fix commit is in the stable pin, then release it. Confidence: medium-high.
- **One merge-train timing is misattributed.** In 48869611626, `MERGE_TRAIN_RELEASE_SUMMARY` reports `examined=0` together with `file_list_fetches=10` and `elapsed_ms=142939` (92% of a 156 s job). The code measures elapsed time and fetches after the lease tick and the final-CI resume, so both counters describe work outside the release loop.
  - **Fix (G1):** split the timings by phase. Confidence: high.
- **Cost and cache health.** Claude spent $38.39 over 30 calls. Its cache hit rate, which I computed by hand, is 92.4%; validate is the lowest family at 79.2%. `cache_hit_rate` is null for every scope that used only Claude (tele-funtoken, validate, implement) (P1). There were 0 `BREAK_GLASS` and 0 `CONTEXT_BUDGET_WARN` lines. Confidence: high.

## Speed Optimizations

**S1: Report runner slot-seconds per workflow family** (critical-path diagnostic)
- **Evidence.**
  - `summary.runner_wait_by_family`, p50 / p95 runner wait:
    - validate: 270 / 542 s (n=7)
    - security_dependency_audit: 553 s
    - finalize_project_26: 316 s
    - npm_audit_gate: 211 / 264 s
    - ci: 174 / 415 s
    - review_autofix: 31 / 484 s
  - Log summaries show queueing much longer than the work:

    | Run | Workflow | Queue wait | Run time |
    |---|---|---|---|
    | 48870019215 | `promote_candidate_follow` | about 107 s | 128 s |
    | 48873439004 | `pr_checks` | about 87 s | 110 s |
    | 48870189189 | `pr_checks` | about 69 s | 84 s |
    | 48869130789 | coding-workflows `orchestrate_poll` | 2 m 41 s | — |

    Each of these logged "All GitHub-hosted runners with label [...] are busy".
  - coding-workflows CI runs took 8,396–13,356 s (48823304332, 48827023456, 48837308023, 48837297196, 48831672198, 48835447360, 48842477569).
- **Root cause (inference).** The account-wide pool is saturated. The collector measures how long jobs wait, but not who holds the slots, so the §26 fold-or-split decisions have no data.
- **Exact change.**
  - In `scripts/collect_workflow_logs.py` `_runner_wait_from_jobs` (line 1020), next to `runner_wait_seconds_sum` (line 1049), add `runner_slot_seconds_sum` (the sum of `completed_at - started_at` per job) and `runner_job_count`. Both come from the same jobs payload.
  - Aggregate them as `runner_slots_by_family`, next to `runner_wait_by_family` (line 1641).
- **Estimated time savings.** None directly. This is a critical-path diagnostic that shows whether the 8.4–13.4 k s CI runs are mostly queue or compute.
- **Implementation risk.** Low. The fields are additive, add no API calls, and are skipped when timestamps are missing.
- Finding check: reopened — `analysis/recommendation-processing-report.md:1239` rejected job-timestamp and queue fields as "telemetry with no consumer". The §26 fold/split rule is now that consumer, and this window shows 69–107 s queues on runs whose work takes seconds (48870019215, 48873439004).

No other speed change passes the check. Validate's long wall time is covered in O1, and review latency (2,000–6,220 s) has no step-level evidence because the logs could not be read.

## Cost Optimizations

**C1: Gate the implement Semble callers so they stop producing runtime fallbacks they can't explain**
- **Evidence.**
  - implement logged `semble_runtime_fallbacks=16`, with `semble_query_calls=0` and `semble_bootstraps=0`:
    - 10 in 48823448110: `Internal: AI Implement [issue:11134]`, 5,665 s, $7.32
    - 6 in 48868490227: $2.10
  - The current code still calls `semble_query_block` without the `semble_should_query` gate:
    - `scripts/implement_step_post_codex_syntax_repair.sh:516`
    - `scripts/implement_diagnose_post_codex_failure.sh:582`
- **Root cause.** These callers skip the readiness gate that the review callers use, so each query falls back with no bootstrap ever attempted (inference).
- **Exact change.**
  ```bash
  if [ -s "${REPAIR_SEMBLE_QUERY_FILE}" ] && declare -F semble_query_block >/dev/null 2>&1 \
    && { ! declare -F semble_should_query >/dev/null 2>&1 || semble_should_query; }; then
  ```
  Apply the same change to the diagnose caller with `DIAGNOSE_SEMBLE_QUERY_FILE`.
- **Estimated savings.** About 16 wasted helper invocations and log lines per window. The bigger gain is that implement's Semble status becomes readable.
- **Quality risk.** None. These queries already fall back today.
- Finding check: recurring — `analysis/recommendation-processing-report.md:2270` records "Semble per-target fallback reasons" as already-implemented, yet this window still shows 16 runtime fallbacks with 0 bootstraps in 48823448110 and 48868490227.

**Semble and Serena assessment** (no separate change):
- **Semble**
  - Volume: 14 queries, 479,121 bytes (about 34.2 KB per query), 59 sources, `static_dup_bytes=0` and 0 echo lines dropped.
    - review_autofix: 9 queries, 442,900 bytes (about 49 KB each).
    - validate: 5 queries, 36,221 bytes (about 7.2 KB each).
  - Bootstraps: 14, with 243,248 ms total (about 17.4 s each), 0 failed and 0 unused. Each bootstrap served exactly one query.
  - Size: a 49 KB review query is about 12k tokens (inference, at 4 bytes per token). Against about 1.84M OpenRouter input tokens per review call (29.4M ÷ 16 calls), that is under 1%. Semble adds no duplicated or noisy context.
- **Contract-test fallbacks.** The 28 contract-test fallbacks (4 in each of 7 CI runs, for example 48823304332) are expected fixture behaviour.
- **Serena.** 0 queries and 0 probes; the 10 fallbacks are covered in R6.
- **Avoidable reruns.** `retries=0` on every row.
- **Model and reasoning.** The poller and judges run `openai/gpt-6-sol` with judge reasoning `high`. No evidence supports changing either.

## Reliability Improvements

**R1: Put the existing failure-cause lines into the failure row** (largest triage gain)
- **Evidence.**
  - 7 validate failures at `validate / validate → Enforce validation outcome`. Five of them had their logs downloaded (48846949157, 48808691126, 48833096914, 48837240862, 48831124827), yet the rows carry only the step name.
  - Review failure 48853719773 at `review / codex-agent → Run reviewer models` (3,847 s, $3.25) also had its log downloaded but has no failure class.
  - Review failure 48825064570 at `Checkout PR head branch` (fun-token) has no stage recorded.
  - The emitters exist: `VALIDATION_FAILURE_SUMMARY` (`scripts/validate_process.sh`), `REVIEWER_ATTEMPT_RESULT … failure_class=` (`scripts/review_run_reviewers.sh`) and `REVIEW_HEAD_CHECKOUT stage= outcome=` (`scripts/review_autofix_step_checkout_pr_head_branch.sh:153`).
  - `scripts/collect_workflow_logs.py` parses none of them; only `RESOLVER_TERMINAL` is parsed.
  - `_normalized_run_view` (`scripts/analyze_workflow_logs.py:228-264`) has no passthrough for cause, resolver or memory fields.
- **Root cause category.** Observability plumbing gap: the causes are emitted but never collected.
- **Exact fix.**
  1. In the collector, add a parser for failed runs only. It stores the last line of each prefix as a `failure_cause` list of `{prefix, fields}`. Each prefix keeps only its own field names:
     - `VALIDATION_FAILURE_SUMMARY`: `status`, `raw_status`, `cycle`, `self_heal_attempt`
     - `REVIEWER_ATTEMPT_RESULT`: `failure_class`, `wd_reason`, `stall_state`, `exit_code`
     - `REVIEW_HEAD_CHECKOUT`: `stage`, `outcome`, `git_exit_class`, `fetch_attempts`

     Values must match `[a-z0-9_]{1,32}`, and the list is capped at 8 entries.
  2. In `_normalized_run_view`:
     ```python
     	for passthrough_key in ("failure_cause", "resolver_terminal", "ai_memory"):
     		passthrough_value = run.get(passthrough_key)
     		if isinstance(passthrough_value, (list, dict)) and passthrough_value:
     			view[passthrough_key] = passthrough_value
     ```
- **Expected impact.** About 10 failures per window gain a cause class, so failures can be split into harness errors, test failures, reviewer timeouts or stalls, and checkout ref or auth errors.
- **Rollback / fail-open.** The keys are additive. A parse error leaves the key out.
- Finding check: recurring — the emitters were recorded as applied: `analysis/recommendation-processing-report.md:802` (`VALIDATION_FAILURE_SUMMARY`), `:1561` (`REVIEWER_ATTEMPT_RESULT`) and `:2262` (`REVIEW_HEAD_CHECKOUT`). Still, this window's 10 validate and review failures reach analysis with no cause.

**R2: Give unselected failures first claim on the summariser**
- **Evidence.** `select_targets` (`scripts/summarize_unselected_runs.py:256-268`) sorts candidates newest-first only. All 100 summaries (`DEFAULT_MAX_SUMMARIES`) went to runs from about 20:23–20:54Z, most of them successes or skips. These 18 unselected failures got none:
  - review 48817295766 (3,504 s)
  - validate 48823012760 and 48812314503
  - security audit 48825757872
  - CI checkout 48822009738
  - review checkout 48825064570
  - npm audit 48825211220
  - 11 `tier1` runs
- **Root cause category.** Selection policy.
- **Exact fix.**
  ```python
  def _summary_target_priority(run: dict[str, Any]) -> int:
  	conclusion = str(run.get("conclusion") or "").lower()
  	if conclusion in ("failure", "timed_out") and _to_int(run.get("duration_seconds"), 0) > 0:
  		return 1
  	return 0
  ```
  Then make the sort key `(_summary_target_priority(r), <created_at>, <run_id>)`, still with `reverse=True`. Update the ordering test that expects pure newest-first.
- **Expected impact.** All 7 unselected failures that actually ran get a summary, displacing 7 recent successes or skips (inference). The token budget is unchanged.
- **Rollback / fail-open.** Order-only. It adds no API calls.
- Finding check: new — the processing report has no verdict on summariser target ordering (its only entries for this file, `:862` and `:1846`, cover other topics), and newest-first ordering is present at `:261-267`.

**R3: Put 0-second failures with no jobs last in log selection**
- **Evidence.**
  - 23 of 39 failures (59%) are 0-second `tier1_*` runs: 11 in mongo-explorer and 12 in fbc_shutdown.
  - Seven of them were selected for logs and returned 404 (48826484627, 48826482413, 48826479941, 48826476773, 48826474436, 48826472279, 48826021734).
  - In the same window, 7 failures that actually ran were `not_selected` (see R2).
  - `select_notable_runs_for_logs` (`scripts/collect_workflow_logs.py:1707-1713`) and `select_runs_for_log_export_categories` (`:1814-1820`) sort failures by `created_at` only.
- **Root cause category.** Selection policy.
- **Exact fix.** After each `_sort_runs_by_created_desc(...)` failure list, apply a stable sort:
  ```python
  failed_runs.sort(key=lambda run: 1 if _to_int(run.get("duration_seconds"), 0) <= 0 else 0)
  ```
  Do the same for `error_runs`. Python's sort is stable, so recency order is kept within each group.
- **Expected impact.** About 7 more useful deep-dives per window and about 7 fewer 404 log requests.
- **Rollback / fail-open.** Order-only, with no new calls.
- Finding check: recurring — `analysis/recommendation-processing-report.md:1539` records 0-second failures as already-implemented in part (404 classification). The extra per-run reads it rejected are not proposed here, and this window still spent 7 slots on 404 archives.

**R4: Get the empty-batch GraphQL guard into the stable pin the consumers use**
- **Evidence.** These six consumer `AI Cancel on PR Close` runs, all at `SCRIPT_REF be4bc9061d69…`, failed `gh api graphql` 5 out of 5 times with `Field must have selections … $owner/$name declared but not used`:

  | Repo | Run |
  |---|---|
  | fbc_shutdown | 48869108100 |
  | bitsafe.io | 48869236247 |
  | multi-user-ai-agent | 48869462230 |
  | mongo-explorer | 48869542088 |
  | binance-blessings | 48869549474 |
  | fun-token-multi-chain | 48869633014 |

  - Each run spent about 20–26 s of its 29–34 s in backoff and printed `##[error]gh command failed after 5 attempts`.
  - On this ref, `_cpr_fetch_pr_state_batches` returns early when the input holds no numeric PR number (`.github/workflows/cancel_on_pr_close.yml:254-257`), and it skips batches with zero aliases (`:274`).
  - The failure therefore matches pre-guard code (inference). The 2026-11-28 fragment `changelog.d/wfopt-2026-11-28-2-cancel-empty-pr-batch.md` is still unfolded on this ref.
- **Root cause category.** Release propagation lag. Per the code, the bug fires only when no PR-linked runs exist, so no cancellation is missed. The cost is wasted calls plus a false error line that feeds heal and triage.
- **Exact fix.**
  1. Run `git merge-base --is-ancestor <guard commit> be4bc9061d69a9874a269792af03ad3bf6866067`.
  2. If the guard commit is not an ancestor, include it in the next stable release.
  3. Next window, confirm the fix by checking that consumer cancel runs log `no PR-linked active runs; skipping PR-state lookup` (already emitted at `:255`).
- **Expected impact.** About 30 fewer GraphQL calls, about 2.5 runner-minutes and 6 fewer false `##[error]` lines per scheduled sweep across the consumers.
- **Rollback / fail-open.** None needed; the guard already fails open.
- Finding check: recurring — `analysis/recommendation-processing-report.md:2304` (applied) and `:2330` (already-implemented) record the guard, but six consumer runs in this window still hit the malformed query.

**R5: Name the step that actually ended a job whose last step succeeded**
- **Evidence.** tele-funtoken `AI Review` 48817295766 failed after 3,504 s. Its `failure_point` shows `job_name="review / codex-agent"`, `step_name=null`, `terminal_step="Pre-review deterministic merge-topology gate"` and `terminal_step_conclusion="success"`. `_terminal_step_of_job` (`scripts/collect_workflow_logs.py:1291-1320`) falls back to the last step that ran. It records neither the first step that never finished nor the time gap.
- **Root cause category.** Observability gap. The cause is likely a runner loss, job timeout or cancellation after that step (inference).
- **Exact fix.** Add two fields to the `extract_failure_point` branch at `:1342-1348`. Both come from the jobs payload the collector already fetches:
  - `first_unfinished_step`: the first step whose `conclusion` is empty.
  - `terminal_gap_seconds`: `job.completed_at` minus the terminal step's `completed_at`.
- **Expected impact.** Separates "the runner died during step X" from "the job hit `timeout-minutes`", which have different fixes.
- **Rollback / fail-open.** Additive. Missing timestamps leave the fields out.
- Finding check: new — the 2026-12-08 report's "Reliability 4" asked for this, but no processing-report verdict exists for it, and `_terminal_step_of_job` still lacks both fields.

**R6: Count MCP fallbacks by reason, so fallbacks from a feature that is switched off don't look like failures**
- **Evidence.**
  - Serena: each of the 5 failed validate runs with telemetry logged `serena_fallbacks=2` (10 total), with 0 queries and `serena_probe_ok/failed/skipped=0`. `scripts/validate_process.sh:855-856` emits `reason=disabled` when `SERENA_ENABLED` is false, and tele-funtoken review log summaries show `SERENA_ENABLED: false` (48871575529). So these are probably healthy fallbacks from a feature that is switched off (inference). They are counted the same as a broken rollout would be.
  - Semble: the 16 implement fallbacks (C1) can't be classified either.
- **Root cause category.** Telemetry fidelity. `cost_audit.py` classifies the line (`:343-346`) but ignores the `reason=` value.
- **Exact fix.**
  - Add `semble_fallback_reasons` and `serena_fallback_reasons` dicts, keyed by `reason=` cut at its first space and capped at 32 characters. Aggregate them the same way as the per-target counters.
  - Add `serena_fallbacks_excluding_disabled`.
- **Expected impact.** Every report can separate `disabled` from `setup-failure`, `binary-unavailable` and `timeout`.
- **Rollback / fail-open.** Additive keys.
- Finding check: reopened — `analysis/recommendation-processing-report.md:1238` rejected the related Serena `reason=disabled` probe telemetry as "no consumer". This report's required split between healthy fallbacks and masked broken rollouts is that consumer, and the 10 validate plus 16 implement fallbacks can't be classified today.

`BREAK_GLASS` and `CONTEXT_BUDGET_WARN`: 0 and 0 across 123 runs with telemetry, so there is no policy or prompt-size pressure.

## AI Memory Health

- **Telemetry found.** One `AI_MEMORY_TELEMETRY` line, in the log summary of 48868490227 (implement, coding-workflows). It has `op=record-run-event`, `event_type=phase_completed`, `ok=true`, `did_push=true`, `push_attempts=2`, `push_retry_reasons=["non_fast_forward"]`, `push_ms=3678`, `clone_ms=2081`, `write_ms=444`, `sparse=true` and `checkout_files=29`.
- **Retrieve operations.** No `retrieve` operation appears anywhere in the input, so these can't be measured: hit rate (`records_selected > 0`), `estimated_tokens` against budget, the `keyword_method` mix, and the `fail_open` and `enabled:false` counts.
- **Push retries.** One retry, caused by a non-fast-forward rejection. That is normal contention, not a problem.

**M1: Carry `ai_memory` into the analysis view** (the same code change as R1 step 2)
- **Evidence.** The collector builds `runs[].ai_memory`. `_normalized_run_view` (`scripts/analyze_workflow_logs.py:228-264`) has no `ai_memory` key (grep finds no match in that file). As a result, none of the 123 telemetry runs carries memory data in this input.
- **Exact change.** Covered by the R1 passthrough loop.
- **Expected impact.** This section becomes measurable from the next window without any new emission.
- Finding check: recurring — `analysis/recommendation-processing-report.md:2308` records `runs[].ai_memory` (M1) as applied on the collector side, but no AI memory data reaches this window's analysis input.

## GH API Call Audit

**G1: Split `MERGE_TRAIN_RELEASE_SUMMARY` timing and fetch counts by phase**
- **Evidence.**
  - coding-workflows `Internal: Cancel on PR Close` 48869611626 logged `MERGE_TRAIN_RELEASE_SUMMARY examined=0 released=0 … file_list_fetches=10 file_list_cache_hits=0 … elapsed_ms=142939`. That is 143 s of a 156 s job, holding a runner slot on a scheduled tick.
  - In `scripts/review_merge_train.sh`, the release loop fetches file lists only after `examined` is incremented (`:3814`, `:3864`). The counters and `elapsed_ms` are read at `:3954-3956`, after `_mt_merge_lease_tick` (`:3940`) and `_mt_final_ci_merge_resume` (`:3943`).
  - So all 10 fetches and nearly all 143 s happened outside the release loop, but are reported as release work.
  - For comparison, tele-funtoken 48869177821 scanned 9 bases in 7,062 ms with 0 fetches.
- **Exact change.** Take `_mt_now_ms` and fetch-counter snapshots before and after each of the two calls. Append these fields to the end of the line (append-only, per the `:3949` convention):
  - `release_loop_ms`
  - `lease_tick_ms`
  - `final_ci_resume_ms`
  - `lease_tick_file_list_fetches`
  - `final_ci_file_list_fetches`
- **Estimated impact.** No change in call count. It shows which phase made the 10 uncached `pulls/{n}/files` reads and used the 143 s. That is needed before deciding whether the lease tick should reuse `_MT_FILES_CACHE` across bases.
- **Rate-limit risk.** None.
- Finding check: reopened — `analysis/recommendation-processing-report.md:2165` rejected elapsed milliseconds as "instrumentation only" (and `:2142` cites "no defect established"). The new evidence shows a defect: the existing fields attribute lease and final-CI work to the release loop (`examined=0` with `file_list_fetches=10` and `elapsed_ms=142939`).

**Other API signals** (no further change):
- `GH_PAT_BUDGET` for `codex-agent`:

  | Run | used_in_job | calls_in_job | paginated_in_job | remaining |
  |---|---|---|---|---|
  | 48870189823 | 498 | 44 | 29 | 4,086 |
  | 48869873459 | 288 | 38 | — | 4,166 |
  | 48869847707 | 220 | 38 | — | 4,463 |
  | 48869688601 | 267 | 24 | — | 4,550 |

  `used_in_job` is about 6–11× `calls_in_job`, which suggests the remaining-delta also counts other jobs sharing the PAT (inference).
- `GH_PR_READ_CACHE` hit rates are low, at 1–2 hits per 3–4 misses (20–40%).
- The sweep 48869567190 made 164 calls, 133 of them in `__run_6`, and dispatched 1 of 43 candidates; most skips were `merge_lease_wait`.
- No HTTP 429s were seen. The lowest `remaining` was 4,086.
- The cancel-close GraphQL waste is covered by R4. These calls follow the §14 batching rules: the GraphQL lookup is already aliased in batches of up to 50 PRs.

## Prompt Cache & Memory System

**P1: Add a Claude-side cache hit rate next to `cache_hit_rate`**
- **Evidence.** `cache_hit_rate` is null for tele-funtoken (7 Claude calls, $8.03), validate (5 calls) and implement (7 calls), because `compute_cache_hit_rate` (`scripts/cost_audit.py:473-484`) reads only `or_*` fields. Hit rates computed by hand from the window totals, as read ÷ (input + write + read):

  | Scope | Claude hit rate |
  |---|---|
  | All | 92.4% (42,672,718 ÷ 46,171,669) |
  | implement | 97.3% |
  | coding-workflows | 94.2% |
  | review_autofix | 90.0% |
  | tele-funtoken | 80.0% |
  | validate | 79.2% |

  Validate per run ranges from 71.0% (48846949157) to 87.3% (48831124827). Each single-call validate run writes about 100k cache tokens and reads 240–709k. The runs are 15–90 min apart, beyond the cache lifetime, so the prefix is rewritten every run (inference).
- **Root cause.** The metric was defined for OpenRouter, before the move to the Claude engine.
- **Exact change.**
  ```python
  def compute_claude_cache_hit_rate(values: dict[str, Any]) -> Optional[float]:
      read = _to_int(values.get("claude_cache_read_tokens"), 0)
      denominator = _to_int(values.get("claude_input_tokens"), 0) + _to_int(values.get("claude_cache_write_tokens"), 0) + read
      return round(max(0.0, min(1.0, read / denominator)), 6) if denominator > 0 else None
  ```
  Expose it as `claude_cache_hit_rate` per run, repo and family. `cache_hit_rate` keeps its meaning (§10).
- **Estimated impact.** Shows cache writes per family; validate's 504k write tokens for 5 calls is the first target. There is no direct token saving.
- Finding check: recurring — `analysis/recommendation-processing-report.md:1152`/`:1413` (already-implemented) and `:2310` (applied) cover only the OpenRouter ratio, and this window still reports null hit rates for $12.81 of Claude-only spend.

On the OpenRouter side (review_autofix, coding-workflows), `cache_hit_rate` is 0.918405 with coverage 1.0. No `CONTEXT_BUDGET_WARN` lines appeared, so prompt growth is not visibly eroding the cache.

## Orchestrator Health

**O1: Log the validated head and tracking issue when validate fails**
- **Evidence.** Validate failures by tracking issue:

  | Tracking issue | Failed runs | Other runs |
  |---|---|---|
  | 6092 | 48831124827 (2,834 s); 48846949157 (4,804 s) | — |
  | 6376 | 48823012760; 48837240862 | passed earlier in 48805666584 |
  | 6380 | 48812314503; 48833096914 | — |
  | 6316 | 48808691126 | passed later in 48833281636 and 48855027202 |

  - `Enforce validation outcome` (`.github/workflows/validate.yml:1881-1899`) prints only `Validation did not pass.`
  - Successful validate runs show `claude_calls=0`, so validate's AI spend appears to occur only on failure (inference).
- **Root cause.** It is impossible to tell whether a second failure re-validated the same head (a wasted hour) or a new one.
- **Exact change.** Before each `exit`, add:
  ```bash
  echo "VALIDATE_ENFORCE outcome=fail status=$(printf '%s' "${VALIDATION_STATUS:-missing}" | tr -c 'a-z_' '_') raw_status=$(printf '%s' "${VALIDATION_RAW_STATUS:-missing}" | tr -c 'a-z_' '_') tracking=$(printf '%s' "${VALIDATE_ENFORCE_TRACKING:-0}" | tr -cd '0-9') head=$(git rev-parse --short=12 HEAD 2>/dev/null || echo unknown)"
  ```
  Add `VALIDATE_ENFORCE_TRACKING: ${{ inputs.tracking_issue }}` to the step `env:`. Exit codes stay 1 and 2, and R1 adds this prefix to the collector whitelist.
- **Expected impact.** Repeat failures on the same head become detectable. There were 3 such pairs this window, about 1 h and $0.9 each.
- **Rollback / fail-open.** Echo only.
- Finding check: new — `analysis/recommendation-processing-report.md:429` lists "earlier validate-failure capture" as unlanded or deferred. The enforce step still prints no status or head.

**Indicators to track:**
- **Unblock judge.** #11143 was escalated with `reason=fixup_blocked` (48869231708). #11016 is holding on `pr_on_branch` 11022 (48871347734).
- **Claude pool.** `TEAM1 five_hour` rose from 0.91 to 0.99 (`allowed_warning`).
- **Poller.** 20 of 229 `orchestrate_poll` runs were cancelled, which is normal coalescing. Poller logs were truncated by 413k–1.26M characters, which hides the poll body.
- **Wave progress.** PR #6455 merged into `orchestrator/project-6092` with `Refs #6092`, so the tracking issue was correctly left open.

## Pipeline Flow Bottlenecks

Ordered by end-to-end impact:

1. **Queueing.** Validate waits 270 / 542 s (p50 / p95) and CI 174 / 415 s. Short jobs queued 69–107 s, and coding-workflows CI wall time is 8.4–13.4 k s with no queue-versus-compute split. → S1.
   - Finding check: reopened — `:1239`; see S1 (48870019215, 48873439004).
2. **Validate retries.** 70% of validate runs fail, costing about 6.9 h of runner time. Three tracking issues failed twice each. → O1 and R1.
   - Finding check: new — O1 (`:429` deferred); R1 is recurring (`:802`).
3. **Review failures and long reviews.** Review runs take 2,000–6,220 s. Three failed: reviewer models (48853719773), a step that never finished (48817295766) and checkout (48825064570). None has a cause class. → R1 and R5.
   - Finding check: recurring — `:1561`/`:2262` emitters applied; the causes are still missing for 48853719773 and 48825064570.
4. **Merge and lease overhead.** The merge-train and lease tick took 143 s with misattributed counters (48869611626), and the sweep dispatched 1 of 43 candidates. → G1.
   - Finding check: reopened — `:2165`; 48869611626.
5. **Scheduled housekeeping noise.** Consumer cancel-close runs spend about 20 s each retrying a deterministic GraphQL error. → R4.
   - Finding check: recurring — `:2304`/`:2330`; 48869633014 and 5 others.
6. **Evidence pipeline.** Log slots go to 404 archives and summaries go to new successes. → R3 and R2.
   - Finding check: recurring (R3, `:1539`) and new (R2).

## Per-Repo Breakdown

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs.** 686 runs, 9 failures (1.31%), p50 9 s / p95 1,527 s.
- **Bottlenecks.** Validate takes 2,604–5,612 s. AI Review runs take 1,561–3,847 s.
- **Failure modes.**
  - 7 validate failures at `Enforce validation outcome`.
  - Review 48853719773 (`Run reviewer models`, $3.25).
  - Review 48817295766, which failed after a successful step.
- **Cost.** Claude $8.03 over 7 calls (validate $4.78, review $3.25). Claude cache hit rate is 80.0%. There were 10 Serena fallbacks.

**Actions:**
1. Log the validated head and tracking issue on validate failure (O1).
   - Finding check: new — `:429` deferred; 48846949157 and 48831124827 failed on #6092.
2. Collect the failure-cause lines into the row (R1).
   - Finding check: recurring — `:802`/`:1561`; 48853719773 has no cause class.
3. Record the first unfinished step and the time gap (R5).
   - Finding check: new — no verdict; 48817295766.

### shubhodeep1/coding-workflows
- **Runs.** 896 runs, 2 failures (0.22%), p50 8 s / p95 1,839.75 s.
- **Bottlenecks.**
  - CI runs of 8,396–13,356 s.
  - Merge-train and lease tick of 143 s (48869611626).
  - Poller queue of 2 m 41 s (48869130789).
- **Failure modes.** CI quick `Prompt tier budget` (48840280391). CI `Checkout repository` (48822009738, 668 s).
- **Cost.** $30.36 over 23 Claude calls. OpenRouter used 16 calls with a cache hit rate of 0.918. 16 Semble runtime fallbacks in implement.

**Actions:**
1. Split merge-train timing and fetches by phase (G1).
   - Finding check: reopened — `:2165`; 48869611626.
2. Report runner slot-seconds (S1).
   - Finding check: reopened — `:1239`; 48870019215 queued about 107 s.
3. Gate the implement Semble callers (C1).
   - Finding check: recurring — `:2270`; 48823448110.

### shubhodeep1/fun-token-multi-chain
- **Runs.** 72 runs, 2 failures (2.8%).
- **Failure modes.** `Dependency Audit Gate (solana)` (48825757872, 697 s; a repository gate, not the pipeline). Review `Checkout PR head branch` (48825064570, 598 s).
- **GH API.** The cancel-close GraphQL error is still live (48869633014).

**Actions:**
1. Ship the cancel guard to the stable pin (R4).
   - Finding check: recurring — `:2304`; 48869633014.
2. Collect the `REVIEW_HEAD_CHECKOUT` stage into the row (R1).
   - Finding check: recurring — `:2262`; 48825064570.
3. Summarise unselected failures first (R2).
   - Finding check: new — no verdict; 48825757872 has no summary.

### shubhodeep1/binance-blessings
- **Runs.** 71 runs, 0 failures, p50 319 s / p95 586.5 s.
- **Issue.** Cancel-close GraphQL waste (48869549474, about 20 s of a 29 s run).

**Actions:**
1. R4.
   - Finding check: recurring — `:2304`/`:2330`; 48869549474.

### shubhodeep1/mongo-explorer
- **Runs.** 69 runs, 11 failures (15.9%). All failures are 0-second `tier1-*` runs; the consumer-side fix is out of scope (`:2306`).
- **Log selection.** 6 of its 404 archives used deep-dive slots.
- **Issue.** Cancel-close GraphQL error (48869542088).

**Actions:**
1. Put 0-second failures last in log selection (R3).
   - Finding check: recurring — `:1539`; 48826484627 and 5 other 404s.
2. R4.
   - Finding check: recurring — `:2304`; 48869542088.

### shubhodeep1/multi-user-ai-agent
- **Runs.** 61 runs, 3 failures (4.9%).
- **Failure modes.** `npm-audit → Run npm run audit:ci` (48826123886, 48825211220) and `finalize → Verify Phase 3 parity` (48826123941). These are repository gates.
- **Issue.** Cancel-close GraphQL error (48869462230).

**Actions:**
1. R4.
   - Finding check: recurring — `:2304`; 48869462230.
2. R2, so these gate failures get summaries.
   - Finding check: new — no verdict; 48825211220 has no summary.

### shubhodeep1/fbc_shutdown
- **Runs.** 72 runs, 12 failures (16.7%), all 0-second `tier1-*` runs. One 404 archive (48826021734).

**Actions:**
1. R3.
   - Finding check: recurring — `:1539`; 48826021734.
2. R4.
   - Finding check: recurring — `:2304`; 48869108100.

### shubhodeep1/bitsafe.io
- **Runs.** 59 runs, 0 failures, p50 242 s / p95 535.3 s.

**Actions:**
1. R4.
   - Finding check: recurring — `:2304`; 48869236247.

## Metrics Appendix

**Runs**

| Scope | Runs | Success | Failure | Cancelled | Other | Fail rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| All | 1,986 | 925 | 39 | 37 | 985 | 1.96% (0.82% excluding tier1) | 11 | 1,451 |
| coding-workflows | 896 | 353 | 2 | 17 | 524 | 0.22% | 8 | 1,839.75 |
| tele-funtoken-msg-scoring | 686 | 250 | 9 | 18 | 409 | 1.31% | 9 | 1,527 |
| fbc_shutdown | 72 | 52 | 12 | 0 | 8 | 16.7% | 124.5 | 515 |
| fun-token-multi-chain | 72 | 58 | 2 | 0 | 12 | 2.8% | 287 | 579.5 |
| binance-blessings | 71 | 59 | 0 | 0 | 12 | 0% | 319 | 586.5 |
| mongo-explorer | 69 | 50 | 11 | 1 | 7 | 15.9% | 140 | 426.8 |
| multi-user-ai-agent | 61 | 51 | 3 | 1 | 6 | 4.9% | 250 | 505 |
| bitsafe.io | 59 | 52 | 0 | 0 | 7 | 0% | 242 | 535.3 |

**Failing families:**
- `tier1_*`: 23 out of 23
- validate: 7 out of 10 (70%)
- review_autofix: 3 out of 235 (1.3%)
- ci: 2 out of 55
- npm_audit_gate: 2 out of 2
- security_dependency_audit: 1 out of 1
- finalize_project_26: 1 out of 1

**Tokens, cost and review telemetry**

| Metric | Value |
|---|---|
| Claude calls / cost | 30 / $38.39 (review_autofix $24.19, implement $9.42, validate $4.78) |
| Claude input / output / cache write / cache read | 562 / 231,476 / 3,498,389 / 42,672,718 |
| Claude cache hit rate (computed) | 92.4% overall; implement 97.3%, review_autofix 90.0%, validate 79.2% |
| `or_calls` (usage available / unavailable) | 16 (16 / 0) |
| OpenRouter prompt / completion / cache read / cache write / total | 1,215,901 / 173,547 / 27,001,063 / 1,182,973 / 29,573,484 |
| `cache_hit_rate` / `_usage_available` / `_coverage` | 0.918405 / 0.918405 / 1.0 (OpenRouter only; null for Claude-only scopes) |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 123 samples) | 32,000 / 9,337,280 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 17 samples) | 138,000 / 6,200,000 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |

**GH API summary**

| Signal | Value |
|---|---|
| `GH_PAT_BUDGET` codex-agent | used 220–498, calls 24–44, lowest remaining 4,086 (48870189823) |
| `GH_PAT_BUDGET` sweep 48869567190 | 164 calls (`__run_6`: 133), remaining 4,661 |
| `GH_PR_READ_CACHE` | hits 1–2, misses 3–4 per review job |
| Cancel-close malformed GraphQL | 6 runs × 5 attempts = 30 wasted calls |
| Merge-train 48869611626 | `file_list_fetches=10`, `cache_hits=0`, `elapsed_ms=142939`, `examined=0` |
| HTTP 429 / secondary rate limit | 0 seen |

**Semble, Serena and MCP**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 14 / 479,121 (about 34.2 KB per query; review 9 / 442,900, validate 5 / 36,221) |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 59 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 14 / 0 / 0 / 243,248 (about 17.4 s each) |
| `semble_fallbacks` (contract-test / runtime) | 44 (28 in CI × 7 runs / 16 in implement 48823448110 and 48868490227) |
| Serena query / response bytes / tool calls / ms | 0 / 0 / 0 / 0 |
| `serena_fallbacks` | 10 (validate, tele-funtoken, 2 per failed run) |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count |
|---|---|
| new | 3 (R2, R5, O1) |
| recurring | 6 (C1, R1, R3, R4, M1, P1) |
| reopened | 3 (S1, R6, G1) |
| unverified | 0 |
| dropped: already fixed on this ref | 2 (standalone checkout-diagnostics emitter and reviewer failure-class emitter; both already emit, and only the collection gap remains, folded into R1) |
| dropped: previously decided | 1 (consumer-side `tier1-*` workflow repair, rejected as outside this repository at `:2306`) |

**Data gaps**
- The run-logs directory is absent.
- 7 log archives returned 404.
- The log summarisation budget of 100 runs was spent on the newest runs.
- The processing report was readable but has no verdicts yet for the 2026-12-08 or the earlier 2026-12-11 reports.
- The window boundaries are inferred from run timestamps.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 2 of 235 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 2 | 12 | 3 | 1 | 0 |
| `openai/gpt-6-luna` | 2 | 8 | 1 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 2 | 9 | 0 | 0 | 0 |
