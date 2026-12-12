<!-- workflow-log-analysis: window_start=2026-12-10T12:56:21Z window_end=2026-12-11T14:14:54Z run=48797031062 -->
I have enough evidence. I'm writing the report.

## Executive Summary

- **Data gaps.** Two repositories are only partly listed (`repositories_truncated`): **shubhodeep1/tele-funtoken-msg-scoring** and **shubhodeep1/coding-workflows**. Each hit the 1,000-run page limit. No repository failed collection. The full run-logs folder (`/home/runner/work/_temp/workflow-log-output`) was **not mounted** in this sandbox, so `errors/`, `slow/` and `recent/` could not be read. Every claim below rests on `analysis_context.json`, the `log_summary` fields, and the current code. Confidence: high.
- **Validate is the least reliable stage, and its failures give no cause.** 5 of 7 validate runs failed (71%), all in tele-funtoken-msg-scoring. They failed at `validate / validate → Enforce validation outcome` (48736928928, 48754817467, 48765427866, 48776809436, 48785383913), and all $4.91 of validate's Claude spend went to those failed runs. That step only prints `Validation did not pass.` (`.github/workflows/validate.yml:1898`). The collector never parses the existing `VALIDATION_FAILURE_SUMMARY` line, so no failure category reaches this report. The fix is two small logging additions (R1). Impact: every validate failure can be triaged from the run row. Confidence: high.
- **One PR's conflict resolver failed 5 times in a row, and the analyzer can't see why.** PR #11089 failed at `review / codex-agent → Run Codex resolver, validate, stage, commit` five times (48722362182, 48730363535, 48737577053, 48745131168, 48754607239). That is about $4.25 of Claude spend on the three runs with telemetry, plus roughly 2 hours of runner time. The collector parses `RESOLVER_TERMINAL` and `ai_memory`, but `_normalized_run_view` (`scripts/analyze_workflow_logs.py:228-264`) drops both fields (R2, M1). Confidence: high on the gap, medium on the cost.
- **Implement drives 64% of Claude spend, and the telemetry can't explain why.** Two tele-funtoken implement runs cost $33.91 of the $52.68 total: 48730634254 ($19.75, 36.6M cache-read tokens over 3 calls) and 48729756696 ($14.16, 29.0M). `cost_audit.py` doesn't capture `num_turns`, so turn inflation can't be told apart from context inflation (C1). The same two runs logged 61 Semble runtime fallbacks with 0 queries and 0 bootstraps. Implement's repair and diagnose callers skip the `semble_should_query` gate the other callers use (C2). Confidence: medium.
- **`cache_hit_rate` is null for the whole window.** It only reads OpenRouter fields (`compute_cache_hit_rate`, `scripts/cost_audit.py:473`), and this window had 0 OpenRouter calls and 33 Claude calls. A Claude-side rate computed from the window's totals is **95.7%**, with clarify lowest at 69.6% (P1). Confidence: high.
- **Runner-pool pressure is the main latency driver.** Median runner waits: CI 6,059 s (n=3), clarify 1,077 s, security_dependency_audit 824 s, review_autofix 395 s (p95 1,257 s, n=19). Log summaries show an 8-minute queue for `cancel_on_pr_close` 48796695960 and a 9-minute queue for `workflow_integrity` 48796699454, each doing about 1–10 s of work. Recommendation S1 adds per-family slot-seconds so §26 fold/split decisions have data. Confidence: medium.

## Speed Optimizations

**S1 — Report runner slot-seconds per workflow family (critical-path diagnostic for §26 decisions)**
- **Evidence:** `summary.runner_wait_by_family` shows long waits: CI p50 6,059 s and p95 7,160 s; clarify 1,077 s; review_autofix p50 395 s and p95 1,257 s. CI runs last 9,592–15,936 s (48736637967, 48765018440, 48741507582). Log summaries quote "All GitHub-hosted runners with label [ubuntu-latest] are busy":
  - 48796699454: about 9 min queued for a 10 s job.
  - 48796695960: about 8 min queued.
  - 48797353494: 88 s queued for a 1 s step.
- **Root cause (inference):** the account-wide concurrency pool is saturated. `tests-system-python` alone fans out with `max-parallel: ${{ fromJSON(vars.CI_SYSTEM_PYTHON_MAX_PARALLEL || '16') }}` (`.github/workflows/ci.yml:3224`). Today we measure how long jobs wait, but not who holds the slots.
- **Exact change:** in `scripts/collect_workflow_logs.py` `compute_run_metrics()`, next to `runner_wait_seconds_sum`, add `runner_slot_seconds` (the sum over jobs of `completed_at - started_at`) and `job_count`. Both come from the job timestamps `_runner_wait_from_jobs` already reads, so no new API calls. Then aggregate a `runner_slots_by_family` block in `scripts/analyze_workflow_logs.py` next to `runner_wait_by_family`.
- **Estimated savings:** none directly. It turns the "fold vs split" and `max-parallel` choices into data-driven decisions. Inference: lowering CI fan-out could cut the 6–20 min queue waits seen on review and clarify.
- **Risk:** low. Additive fields, no API calls, fail-open when job timestamps are missing.
- Finding check: reopened — the prior verdict at `analysis/recommendation-processing-report.md:1239` rejected "job timestamp, runner and queue-duration fields … as telemetry with no consumer". The §26 fold/split rule and this report's runner-pressure analysis are now the consumer, and this window shows 8–9 min queues on 1–10 s jobs (48796699454, 48796695960).

**S2 — Comment-event wrapper fan-out (queue noise rather than slot use)**
- **Evidence:** about 1,207 of 3,049 runs (40%) ended `skipped` or `other`:
  - clarify 193 of 222
  - plan 157 of 186
  - implement 165 of 184
  - orchestrate_clarify_respond 174 of 185
  - workflow_failure_heal 268 of 277
  - check_failure_triage 250 of 251

  One comment burst on issue #11117 produced 4 skipped runs per comment (48800464703, 48800464680, 48800464565, 48800464640, then 48800276252/078/151, then 48798702471/430/469), and all four have `empty_log_archive`.
- **Root cause:** the clarify, plan, implement and orchestrate-clarify-respond wrappers each trigger on `issue_comment: types: [created]` (verified in `workflow-templates/ai-{clarify,plan,implement,orchestrate-clarify-respond}.yml`). GitHub can't filter comment bodies at the trigger, so every comment creates 4 runs. A false job-level `if:` takes no runner, but per §26 it still floods the queue and the API.
- **Exact change:** this is broader-scope work that needs a plan. Add one `ai-issue-comment-router.yml` that classifies the comment (command, answer or other) in one job and dispatches only the matching reusable workflow. Keep the old wrappers callable during migration (§10).
- **Estimated savings:** about 3 of every 4 comment-triggered run records (inference), which also cuts `workflow_run` cascades into heal and triage.
- **Risk:** medium. Routing semantics change, and the wrappers are consumer-installed.
- Finding check: new — the prior entry "queue-noop-fanout-reduction" is listed as deferred broader work (`analysis/recommendation-processing-report.md:736`, also `:775`), and the cause is still present in the four templates.

## Cost Optimizations

**C1 — Capture `num_turns` and `duration_ms` from Claude result lines**
- **Evidence:**
  - Implement family: $33.91 of $52.68 (64.4%), from just two runs. 48730634254 cost $19.75 with 3 calls, 36,571,249 cache-read tokens, 117,982 output tokens and 7,955 s. 48729756696 cost $14.16 with 3 calls, 29,020,538 cache-read tokens and 6,736 s. That is about 10–12M cache-read tokens per call.
  - The unblock-judge summary for 48798806546 shows the stream-json result line carries `num_turns=2` and `duration_ms`. `cost_audit.py` discards both (`CLAUDE_COUNT_KEYS`, `scripts/cost_audit.py:128-134`).
- **Root cause:** cache-read volume is roughly turns × context size, so without `num_turns` "too many turns" can't be told apart from "context too large".
- **Exact change:** in `parse_log` (`scripts/cost_audit.py`, at the `parse_claude_result_line` branch around line 857), add `claude_num_turns += _to_int(claude_event.get("num_turns"), 0)` and `claude_duration_ms += _to_int(claude_event.get("duration_ms"), 0)`. Then add both keys to `CLAUDE_COUNT_KEYS`, `RUN_COST_TELEMETRY_FIELDS` and the aggregate dicts, all additive.
- **Estimated savings:** none directly. It enables a targeted turn cap or context trim on a stage that costs about $17 per long implement run.
- **Quality risk:** none, since this is telemetry only.
- Finding check: new — "implement hard budget / stop condition" (`analysis/recommendation-processing-report.md:604`) and "implement reasoning-and-reuse defaults" (`:654`) are recorded as deferred, not rejected, and the cause is still present (no turn telemetry in `CLAUDE_COUNT_KEYS`).

**C2 — Stop the implement Semble fallback stream and name its real cause**
- **Evidence:** the implement family logged `semble_runtime_fallbacks=61` (28 in 48730634254, 33 in 48729756696) with `semble_query_calls=0` and `semble_bootstraps=0`.
- **Root cause:** `implement_step_post_codex_syntax_repair.sh:516` and `implement_diagnose_post_codex_failure.sh:582` call `semble_query_block` without the `semble_should_query` gate. The reviewer, conflict-resolver and rb-judge callers do use it (`review_run_reviewers.sh:3282-3290`, `review_conflict_resolve.sh:5265-5274`, `review_rb_judge.sh:1186`). Two paths in `semble_ensure_ready` return 1 silently: `SEMBLE_ENABLED`≠true or eager mode (line 227), and a state file that already says `failed` (line 230). Every later query then logs a generic `reason=binary-unavailable` (line 330). Since no `SEMBLE_BOOTSTRAP` line appeared, the 61 fallbacks probably came from one of those silent paths (inference).
- **Exact change:**
  1. Gate both implement callers the same way the review callers are gated:
     ```bash
     if [ -s "${REPAIR_SEMBLE_QUERY_FILE}" ] && declare -F semble_query_block >/dev/null 2>&1 \
       && { ! declare -F semble_should_query >/dev/null 2>&1 || semble_should_query; }; then
     ```
  2. In `semble_query_block`, keep `reason=binary-unavailable` and append an additive `cause=` field: `disabled`, `eager_not_ready` or `prior_bootstrap_failed`.
- **Estimated savings:** about 60 noise lines per long implement run and the repeated helper calls. The diagnostic gain is the larger benefit.
- **Quality risk:** none. Queries that would have fallen back are skipped, and the fallback context is unchanged.
- Finding check: recurring — `analysis/recommendation-processing-report.md:2270` records "Semble per-target fallback reasons" as already-implemented, yet this window still shows 61 runtime fallbacks whose cause can't be identified, in 48730634254 and 48729756696.

**Semble and Serena assessment (no separate change):**
- Semble ran 9 queries for 129,996 logged bytes, about 14.4 KB per query, with 32 sources and `static_dup_bytes=0`. So it isn't duplicating static context.
- It also ran 9 bootstraps for 9 queries, with 159,049 ms total (about 17.7 s per query). Each bootstrap served exactly one query, in validate (5) and review_autofix (4).
- This is under 1% of validate's 30–72 min wall time. The index-cache idea that would amortize it was rejected on safety grounds (see Metrics Appendix, dropped).
- Serena made 0 queries and logged 10 fallbacks (validate, 2 per run). Those are treated under R5.

## Reliability Improvements

**R1 — Put the validation failure category into the failing step and the run row**
- **Evidence:** 5 of 7 validate runs failed at `validate / validate → Enforce validation outcome`. The step prints only `Validation did not pass.` (`.github/workflows/validate.yml:1898`) or `(harness error)`. `scripts/validate_process.sh:61/1369/2179` emits `VALIDATION_FAILURE_SUMMARY … status= raw_status= cycle= self_heal_attempt=`, but `scripts/collect_workflow_logs.py` has no parser for it (grep found nothing), so failure rows show no category. Tracking issue 6372 failed twice (48736928928, 48776809436). Issue 6380 failed in 48754817467 and then passed in 48772557157 after 5,301 s.
- **Root cause category:** observability gap.
- **Exact fix:**
  ```bash
  # validate.yml "Enforce validation outcome", before each exit
  echo "VALIDATE_ENFORCE outcome=fail status=$(printf '%s' "${VALIDATION_STATUS:-missing}" | tr -c 'a-z_' '_') raw_status=$(printf '%s' "${VALIDATION_RAW_STATUS:-missing}" | tr -c 'a-z_' '_')"
  ```
  Add a `VALIDATION_FAILURE_SUMMARY` parser to the collector that stores `runs[].validation_summary = {status, raw_status, cycle, self_heal_attempt, fix_issues}`, and carry it through `_normalized_run_view`.
- **Expected impact:** every validate failure becomes classifiable without downloading logs (5 runs per day at this rate). Pass, flaky and harness failures can then be separated.
- **Rollback / fail-open:** echo-only. The exit codes (1 and 2) are unchanged.
- Finding check: recurring — `analysis/recommendation-processing-report.md:802` records `VALIDATION_FAILURE_SUMMARY` emission as applied, but this window's 5 validate failures still reach analysis with no category. "Earlier validate-failure capture" is deferred at `:429`.

**R2 — Carry `resolver_terminal` through to the analysis view (PR #11089 repeats)**
- **Evidence:**
  - PR #11089 failed 5 times in a row at `review / codex-agent → Run Codex resolver, validate, stage, commit`: 48722362182 at 05:39, 48730363535 at 06:42, 48737577053 at 07:35, 48745131168 at 08:28 and 48754607239 at 09:29.
  - Durations were 1,130–1,875 s. The three with telemetry cost $1.51, $1.40 and $1.34.
  - The PR succeeded at 11:22 (48772493291).
  - The collector parses `RESOLVER_TERMINAL` (`collect_workflow_logs.py:160-182`), but `_normalized_run_view` drops it, so `exit_class` and `fp_tier` never reach this report.
- **Root cause category:** analysis plumbing gap. The same-head breaker was rejected only because `exit_class` data was missing.
- **Exact fix:** in `scripts/analyze_workflow_logs.py` `_normalized_run_view`, copy `run.get("resolver_terminal")` (already sanitized by the collector, at most 16 entries) and `run.get("ai_memory")` when they are a non-empty list or dict.
  ```python
  	for passthrough_key in ("resolver_terminal", "ai_memory"):
  		passthrough_value = run.get(passthrough_key)
  		if isinstance(passthrough_value, (list, dict)) and passthrough_value:
  			view[passthrough_key] = passthrough_value
  ```
- **Expected impact:** gives the evidence the rejected breaker was waiting on. Repeated failures on the same PR cost about $1.4 and about 25 min of runner time each.
- **Rollback / fail-open:** additive keys.
- Finding check: recurring — `analysis/recommendation-processing-report.md:2302` records the collector-side `RESOLVER_TERMINAL` parser as applied, but this window's analysis input still has no resolver exit data for the 5 PR #11089 failures. The breaker itself (`:2303`, rejected) is not reopened here.

**R3 — Add stage-specific cause lines to the trusted-support-commit API-read paths**
- **Evidence:** `review / gate → Resolve trusted review support commit` failed 5 times in coding-workflows: 48722469420 (1,953 s), 48731751752 (1,265 s), 48725288222 (489 s), 48725282460 (342 s) and 48751801579 (169 s, deep-dive selected but not readable here). In the step, the identity, tag-type, protection and SHA checks have `::error::` lines, but `support_tag_json="$(gh_api_retry …)"` (lines 539, 543) and `support_main_json="$(gh_api_retry …)"` (line 555) exit through `set -e` with no step-attributed cause.
- **Root cause category:** transient GitHub API failure (inference, since clarify 48759321689 hit a GH_PAT rate limit the same morning) or protection state, which can't be told apart today.
- **Exact fix:**
  ```bash
  support_main_json="$(gh_api_retry repos/shubhodeep1/coding-workflows/branches/main)" || {
    echo "::error::REVIEW_SUPPORT_RESOLVE outcome=fail stage=main_branch_read"
    exit 1
  }
  ```
  Use the same pattern with `stage=stable_tag_ref_read` and `stage=stable_tag_object_read`. Don't read `GH_API_RETRY_LAST_KIND` here: it is set inside the command-substitution subshell, so it isn't visible.
- **Expected impact:** splits the 5 failures per window into API failures and trust-policy failures. API failures can then go to a retry or heal rule.
- **Rollback / fail-open:** message-only. The step still fails closed (§6).
- Finding check: recurring — `analysis/recommendation-processing-report.md:1913` and `:2317` record retry and cause lines as already-implemented, yet 5 failures of this step in this window still can't be classified.

**R4 — Recover clarification posts rejected by a rate limit**
- **Evidence:**
  - Clarify run 48759321689 failed at `clarify / clarify → Post clarification questions` after $0.4456 of model spend.
  - Per the Stall Judge text quoted in the log summary of 48798698651, it "failed on a transient GH_PAT rate limit", and #11117 sat in `ai:clarification` for 66 min. Downstream runs 48787492246 and 48774567818 were blocked, and only stall recovery (plan 48798702477) moved the issue forward.
  - `gh_retry` forces `max_attempts=1` for unsafe POSTs (`scripts/gh_helpers.sh:3357`). That applies even when GitHub rejected the request before processing it.
- **Root cause category:** retry policy and a transient API limit.
- **Exact fix:** in `clarify.yml` `Post clarification questions` (line 2427), when the POST fails:
  1. List the issue's newest comments with `gh_retry` (a GET is retryable) and look for `<!-- ai:clarification-questions -->` posted after the run started.
  2. If it's there, recover its `id` and log `CLARIFY_POST outcome=recovered`.
  3. Otherwise wait out the limit and POST once more, logging `CLARIFY_POST outcome=retried`.
  4. If that also fails, log `CLARIFY_POST outcome=fail` and exit non-zero.
- **Expected impact:** removes one class of 60+ min clarify stalls and keeps the paid model output.
- **Rollback / fail-open:** the marker check prevents duplicate comments. Keep the original fail path as the final branch.
- Finding check: new — no prior verdict on rate-limit recovery for clarify POSTs. The `:589` entry only covers the `gh_retry` shim on this step, and the single-attempt POST cap is still present at `gh_helpers.sh:3357`.

**R5 — Count MCP fallbacks by reason in cost_audit**
- **Evidence:** in validate, each run logged 2 Serena fallbacks (10 total) with `serena_probe_ok/failed/skipped=0` and 0 queries. Log summary 48796696115 shows `SERENA_ENABLED: false` for that consumer, and `validate_process.sh:856` emits `reason=disabled` in that case. So these 10 are probably healthy, configured-off fallbacks (inference), yet they count the same as real failures. Semble has the same problem (C2). `cost_audit.py:898-928` increments `fallbacks` per target but ignores `reason=`.
- **Root cause category:** telemetry fidelity. A masked broken rollout looks the same as a feature that is switched off.
- **Exact fix:** add `out["semble_fallback_reasons"][reason_class] += 1` and `out["serena_fallback_reasons"][reason_class] += 1`, where `reason_class` is the `reason=` value cut at its first space (Semble's `exit=<n> <stderr>` form) and capped at 32 characters. Aggregate them like `semble_targets`, and add a `*_fallbacks_excluding_disabled` counter.
- **Expected impact:** separates `disabled` from `binary-unavailable`, `timeout` and `lazy-bootstrap-failed` in every report.
- **Rollback / fail-open:** additive keys.
- Finding check: new — prior verdicts cover emitting reasons (`analysis/recommendation-processing-report.md:2270`) and splitting contract-test from runtime counts (`:2247`), not aggregating by reason. `cost_audit.py:898-928` still drops `reason=`.

`BREAK_GLASS` and `CONTEXT_BUDGET_WARN`: 0 and 0 across all 128 runs with log telemetry. No policy or prompt-size pressure is visible. `SERENA_PROBE`: none emitted.

## AI Memory Health

No `AI_MEMORY_TELEMETRY` lines are in the provided input. Every log summary that mentions it says it is absent from the visible (truncated) logs, and the deep-dive folders could not be read. Retrieve hit rate, `estimated_tokens` against budget, `keyword_method` mix, `fail_open` and `enabled:false` counts **cannot be measured this window**.

**M1 — Carry `runs[].ai_memory` into the analysis view**
- **Evidence:** the collector builds `runs[].ai_memory` (`_copy_ai_memory`). `_normalized_run_view` in `scripts/analyze_workflow_logs.py:228-264` copies only `log_summary`, `cost_telemetry`, `reviewer_findings` and the diagnostic status fields. So even runs whose logs carried telemetry arrive here without it.
- **Exact change:** the same passthrough as R2 (one code change covers both keys).
- **Expected impact:** this section becomes measurable from the next window, with no new emission.
- Finding check: recurring — `analysis/recommendation-processing-report.md:2308` (M1, applied) added collector-side `runs[].ai_memory`, but this window's analysis input still has no AI memory data for any of the 128 telemetry runs.

## GH API Call Audit

**G1 — Count `merge_lease_wait` skips in `AUTOFIX_SWEEP_END`**
- **Evidence:** in sweep 48797850774 (coding-workflows), `GH_PAT_BUDGET … remaining=3701 used_in_job=92 calls_in_job=126`, of which 95 were in `__run_6` (enumerate and dispatch). Only 1 of 45 candidates was dispatched (#10808). Per the summary, most skips were `reason=merge_lease_wait` (#11091, #11086, #11084, #10809). The skip at `.github/workflows/review_autofix_sweep.yml:943` reads labels from the snapshot row, so it costs no API call, which is good. But it increments no counter: the `AUTOFIX_SWEEP_END` lines (lines 476, 491, 1218) carry `skipped_active`, `skipped_merge_queued` and `skipped_verdict_wait`, not lease waits.
- **Exact change:** add `skipped_merge_lease_wait=0` next to `skipped_verdict_wait=0` (line 442), increment it before `continue` at line 948, and append `skipped_merge_lease_wait=${skipped_merge_lease_wait}` to the END lines.
- **Estimated impact:** no change in call count. It exposes the main reason PRs aren't being dispatched (lease starvation vs a healthy queue) at zero API cost.
- **Rate-limit risk:** none.
- Finding check: new — there is no prior verdict on sweep lease-wait accounting. The skip branch at line 943 still has no counter.

Other volumes in this window look healthy:
- `post-merge-validate-dispatch` in 48796696115 used 2 calls (`remaining=3905`).
- The merge-train release in 48796695960 showed `file_list_fetches=0 active_listing_calls=0 elapsed_ms=800`.
- Sign plan approval makes at most 3 REST calls.

The one rate-limit incident is the clarify POST (R4). The repository's §14 batching helpers aren't implicated by any evidence this window.

## Prompt Cache & Memory System

**P1 — Add a Claude-side cache hit rate**
- **Evidence:** `cache_hit_rate`, `cache_hit_rate_usage_available` and `cache_hit_rate_coverage` are `null` for every repo, family and run. `compute_cache_hit_rate` (`scripts/cost_audit.py:473-484`) only reads `or_*` fields, and `or_calls=0` across all 3,049 runs. Window Claude totals: input 726, cache write 3,375,740, cache read 75,832,533 → **95.7%**. By family:

  | Family | Hit rate |
  |---|---|
  | implement | 97.6% |
  | plan | 87.2% |
  | review_autofix | 87.1% |
  | validate | 84.3% |
  | clarify | 69.6% |

  Clarify 48799231201 wrote more to the cache than it read (83,430 written vs 34,682 read). The unblock judge in 48798806546 wrote 36,322 and read 68,764.
- **Root cause:** the metric was defined before the move to the Claude engine.
- **Exact change:**
  ```python
  def compute_claude_cache_hit_rate(values: dict[str, Any]) -> Optional[float]:
      read = _to_int(values.get("claude_cache_read_tokens"), 0)
      denominator = _to_int(values.get("claude_input_tokens"), 0) + _to_int(values.get("claude_cache_write_tokens"), 0) + read
      return round(max(0.0, min(1.0, read / denominator)), 6) if denominator > 0 else None
  ```
  Expose it as `claude_cache_hit_rate` per run, repo and family, next to the existing field. `cache_hit_rate` keeps its meaning (§10).
- **Estimated impact:** shows where cache writes are wasted. Clarify's roughly 42K write per call is the first candidate for a stable-prefix review (inference). Cache writes are 3.38M tokens for the window.
- Finding check: new — prior cache-rate verdicts (`analysis/recommendation-processing-report.md:1152`, `:2310`) cover only the OpenRouter formula. The Claude gap is present in `cost_audit.py:473`.

No `CONTEXT_BUDGET_WARN` was observed, so prompt growth isn't measurably eroding the cache.

## Orchestrator Health

**O1 — Name the missing credential when signed auto-approval skips**
- **Evidence:** in tele-funtoken-msg-scoring, `sign-automated-approval → Sign plan approval` printed "Signed auto-approval skipped: required credentials are unset" in 48797353494 (issue 6432) and 48797096552 (issue 6429). `APPROVAL_SECRET` was empty while `AI_PIPELINE_APPROVER_LOGIN` was set. Each job waited 63–88 s for a runner to do 1 s of work, and the plans got no signed `/approved`. The later implement wrappers for 6429 and 6432 were all `skipped` (48797096555, 48798626860, 48797353479, 48798818497), which suggests the plans are waiting for a human (inference).
- **Root cause:** the consumer secret `AI_PIPELINE_APPROVAL_SECRET` is absent. The template line `workflow-templates/ai-plan.yml:164-166` doesn't say which input is missing and exits 0 with no warning.
- **Exact change** (template; consumers pick it up through the wrapper sync):
  ```python
  missing = [name for name, value in (("GH_PAT", token), ("AI_PIPELINE_APPROVAL_SECRET", secret), ("AI_PIPELINE_APPROVER_LOGIN", approver)) if not value]
  if missing:
      print(f"::warning::PLAN_AUTO_APPROVAL outcome=skip reason=credentials_unset missing={','.join(missing)}")
      raise SystemExit(0)
  ```
  Apply the same change to `workflow-templates/ai-implement.yml`. Only names are printed, never values (§6).
- **Expected impact:** a silent approval stall becomes a visible annotation that heal and triage can key on.
- Finding check: new — there is no prior verdict on auto-approval credential diagnostics (no `APPROVAL_SECRET` match in the report). The quiet skip is present at `ai-plan.yml:164-166`.

Indicators to track:
- Stall-recovery auto-answers (#11117 needed `/answer [auto-answered-by-orchestrator]` after 66 min).
- `CLARIFY_POST outcome` (R4).
- `skipped_merge_lease_wait` (G1).
- The 25 cancelled `orchestrate_poll` runs out of 649. They are normal coalescing (48798055765 `cancelled_before_first_step`).

Poller cycles took 130–974 s in the log summaries, and their logs were truncated by 413–685K characters. `ORCH_POLL_CYCLE_SUMMARY` already exists (`:2263`), but no row in this input carried it.

## Pipeline Flow Bottlenecks

Ordered by end-to-end impact:

1. **Queueing (runner pool).** This dominates CI: the CI p50 runner wait of 6,059 s against slow-run durations of 9.6–15.9 k s suggests roughly half to two-thirds of CI wall time is queue (inference, n=3). It also delays review_autofix (p50 395 s), clarify (1,077 s) and validate (116 s). → S1.
2. **Validate compute and retries.** p50 is 4,040 s and 71% of runs fail, and failed runs can't be classified. Issue 6372 has already looped twice. → R1.
3. **Review retries on the same PR.** PR #11089 failed 5 times in about 4 hours, for about 2 h of runner time. → R2, then a breaker decision.
4. **Implement compute.** Two runs took 6,736 s and 7,955 s and cost $33.91. → C1, C2.
5. **Clarify / plan control overhead.** #11117 needed a 66-min stall recovery (R4). Every comment fans out to 4 wrapper runs (S2). In tele-funtoken, approval stalls after plan (O1).
6. **Merge / conflict.** Lease waits are the dominant sweep skip but aren't counted. → G1.

## Per-Repo Breakdown

### shubhodeep1/tele-funtoken-msg-scoring (truncated: 1,000 runs listed)
- **Bottlenecks:** validate wall time (3,624–5,301 s); implement runs of 6,736 and 7,955 s.
- **Failure modes:** 5 validate failures at `Enforce validation outcome`; 1 `Run reviewer models` failure (48731925770, $1.48); 1 `Evaluate review gate` failure (48751338135).
- **Cost:** $44.15 of $52.68, implement-dominated.
1. Validation failure category in the run row (R1). Finding check: recurring — `:802` applied emission; 5 uncategorized failures this window (48736928928 …).
2. Claude turn telemetry for implement (C1). Finding check: new — `:604`/`:654` deferred; 48730634254 cost $19.75 with no turn data.
3. Name the missing approval credential (O1). Finding check: new — no prior verdict; 48797353494 and 48797096552 skipped quietly.

### shubhodeep1/coding-workflows (truncated: 1,000 runs listed)
- **Bottlenecks:** CI queueing (runs of 9.6–15.9 k s); review runs of 2,000–5,400 s.
- **Failure modes:** 5 trusted-support-commit gate failures; 5 PR #11089 resolver failures; 2 CI test failures (48753999963 `Workflow failure heal contract and driver tests`, 48724428416 `Validation bootstrap and family direct-run tests`); clarify rate-limit failure 48759321689; implement failure 48763590998 (2 Claude calls with 0 tokens).
- **Cost:** $8.54.
1. Pass `resolver_terminal`/`ai_memory` through the analyzer view (R2/M1). Finding check: recurring — `:2302`/`:2308` applied collector parse; data absent from this window's input.
2. Stage tokens on support-commit API reads (R3). Finding check: recurring — `:1913`/`:2317`; 5 failures this window.
3. Rate-limit recovery for clarify posts (R4). Finding check: new — no prior verdict; 48759321689.

### shubhodeep1/fun-token-multi-chain
- 237 runs, 3 failures (1.3%). `Dependency Audit Gate (solana)` failed twice (48748974635, 48710719448) and `Evaluate review gate` once (48710720521). Poller run 48798569373 waited about 3 min for a runner.
1. Runner slot-seconds per family (S1). Finding check: reopened — `:1239` rejection answered by the §26 consumer; 48798569373 queued about 3 min.

### shubhodeep1/binance-blessings
- 227 runs, 3 failures: `Run reviewer models` 48596761962 (3,138 s); `Evaluate review gate` 48576068822 and 48586594495. No Claude telemetry was captured.
1. MCP fallback reason bucketing, so review failures can be checked against Semble/Serena state (R5). Finding check: new — `:2270` covers emission only; reason aggregation is absent in `cost_audit.py:898-928`.

### shubhodeep1/mongo-explorer
- 140 runs, 0 failures, p95 882 s. No log telemetry (0 runs). There are no repo-specific findings.
1. S1 (shared). Finding check: reopened — `:1239`; no repo-specific run evidence this window.

### shubhodeep1/multi-user-ai-agent
- 147 runs, 0 failures. Poller 48798816383 queued about 11 s and reported `SEMBLE_AVAILABLE=false` (expected under lazy mode).
1. S1 (shared). Finding check: reopened — `:1239`; 48798816383 shows runner contention.

### shubhodeep1/fbc_shutdown
- 149 runs, 0 failures. Poller 48798102349 queued about 150 s of its 275 s total.
1. S1 (shared). Finding check: reopened — `:1239`; 48798102349 spent more than 50% of its time queued.

### shubhodeep1/bitsafe.io
- 149 runs, 0 failures. Poller 48798462387 queued about 19 s.
1. S1 (shared). Finding check: reopened — `:1239`; 48798462387 shows runner contention.

## Metrics Appendix

**Runs**

| Scope | Runs | Success | Failure | Cancelled | Other | Fail rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| All | 3,049 | 1,657 | 28 | 37 | 1,327 | 0.92% | 86 | 1,479 |
| tele-funtoken-msg-scoring* | 1,000 | 323 | 7 | 28 | 642 | 0.70% | 7 | 1,449 |
| coding-workflows* | 1,000 | 389 | 15 | 8 | 588 | 1.50% | 8 | 2,303 |
| fun-token-multi-chain | 237 | 181 | 3 | 1 | 52 | 1.27% | 233 | 1,136 |
| binance-blessings | 227 | 179 | 3 | 0 | 45 | 1.32% | 274 | 1,382 |
| bitsafe.io | 149 | 149 | 0 | 0 | 0 | 0% | 232 | 1,114 |
| fbc_shutdown | 149 | 149 | 0 | 0 | 0 | 0% | 169 | 537 |
| multi-user-ai-agent | 147 | 147 | 0 | 0 | 0 | 0% | 232 | 1,196 |
| mongo-explorer | 140 | 140 | 0 | 0 | 0 | 0% | 182 | 882 |

\* truncated at the page limit.

**Failing families:** validate 5/7 (71.4%), review_autofix 16/365 (4.4%), ci 2/51 (3.9%), security_dependency_audit 2/2, clarify 1/222, implement 1/184, orchestrate_clarify_respond 1/185.

**Claude / cost telemetry** (128 runs with log telemetry; OpenRouter and Codex calls were 0)

| Family | Calls | Cost USD | Cache write | Cache read | Claude cache hit rate (computed) |
|---|---|---|---|---|---|
| implement | 8 | 33.91 | 1,626,994 | 65,591,787 | 97.6% |
| plan | 8 | 6.35 | 553,886 | 3,765,924 | 87.2% |
| review_autofix | 7 | 5.73 | 503,078 | 3,400,395 | 87.1% |
| validate | 5 | 4.91 | 491,684 | 2,645,569 | 84.3% |
| clarify | 3 | 1.12 | 127,454 | 291,330 | 69.6% |
| unblock_judge_dispatch | 2 | 0.67 | 72,644 | 137,528 | 65.4% |
| **Total** | 33 | 52.68 | 3,375,740 | 75,832,533 | 95.7% |

Output tokens: 363,191. Input tokens: 726.

**Additive review telemetry**

| Metric | Value |
|---|---|
| `cache_hit_rate` / `_usage_available` / `_coverage` | null (no OpenRouter calls) |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 7,000 / 12,365,000 (126 samples) |
| `break_glass_count` | 0 |
| `context_budget_warn_count` | 0 |

**Runner wait (s)**

| Family | p50 | p95 | n |
|---|---|---|---|
| ci | 6,059 | 7,160 | 3 |
| clarify | 1,077 | 1,077 | 1 |
| security_dependency_audit | 824 | 930 | 2 |
| review_autofix | 395 | 1,257 | 19 |
| implement | 381 | 381 | 1 |
| cancel_on_pr_close | 187 | 308 | 2 |
| orchestrate_clarify_respond | 145 | 145 | 1 |
| validate | 116 | 305 | 5 |
| orchestrate_poll | 0 | 0 | 25 |
| workflow_integrity | 0 | 0 | 3 |

**GH API (from log summaries)**

| Run | Job | Calls | Remaining | Notes |
|---|---|---|---|---|
| 48797850774 sweep | sweep | 126 (95 in `__run_6`, 32 paginated) | 3,701 | 1 of 45 dispatched; lease-wait skips not counted |
| 48796696115 review | post-merge-validate-dispatch | 2 | 3,905 | — |
| 48796695960 cancel-on-close | merge-train release | file_list_fetches=0, active_listing_calls=0 | — | elapsed_ms=800 |
| 48759321689 clarify | Post clarification questions | — | — | GH_PAT rate limit (per Stall Judge quote) |

**Semble**

| Family | Queries | Logged bytes | Bootstraps (ms) | Sources | Static-dup bytes | Fallbacks (runtime / contract-test) |
|---|---|---|---|---|---|---|
| validate | 5 | 36,664 | 5 (83,647) | 13 | 0 | 0 / 0 |
| review_autofix | 4 | 93,332 | 4 (75,402) | 19 | 0 | 0 / 0 |
| implement | 0 | 0 | 0 | 0 | 0 | 61 / 0 |
| ci | 0 | 0 | 0 | 0 | 0 | 0 / 40 |
| **Total** | 9 | 129,996 (≈14.4 KB/query) | 9 (159,049; 0 failed, 0 unused) | 32 | 0 | 61 / 40 |

Per-target Semble rows are not available in this input.

**Serena**

| Target | Queries | Response bytes | Fallbacks | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|---|---|---|
| validate (family-level; target not exposed) | 0 | 0 | 10 | 0 | 0 | 0 |

There is no per-tool Serena breakdown (0 queries). Other MCP servers observed: none.

**Findings check**

| Status | Count |
|---|---|
| new | 8 (S2, C1, R4, R5, G1, P1, O1, plus the tele-funtoken O1 repeat counted once) |
| recurring | 5 (C2, R1, R2, R3, M1) |
| reopened | 1 (S1) |
| unverified | 0 |
| dropped: already fixed on this ref | 2 (`workflow_integrity` push path filter, already present with the PR trigger deliberately unfiltered per `workflow-templates/ai-workflow-integrity.yml:17-26`; the comment-trigger `types: [created]` filter, already present) |
| dropped: previously decided | 4 (fun-token-multi-chain dependency audit, out of repo `:2333`; CI first-failing-test logging `:2283`; Semble index cache restore `:2297`/`:2327`; poller `SEMBLE_AVAILABLE=false` under lazy mode `:2211`) |

**Data gaps**
- The run-logs folder was not mounted (`/home/runner/work/_temp/workflow-log-output` missing), so the deep-dive folders for 48751801579, 48753999963, 48724428416, 48763590998 and the validate failures were unreadable.
- Two repositories were truncated at the page limit.
- `success_sample_rate=0.07`, with only 1 sampled success run.
- `reviewer_findings.runs_with_lines=0` across 365 review runs.
- No `AI_MEMORY_TELEMETRY`, `ORCH_POLL_CYCLE_SUMMARY` or `RESOLVER_TERMINAL` data reached the input (see R2/M1).
- `analysis/recommendation-processing-report.md` was readable and was used for all finding checks.

**Next collection steps**
- Mount or regenerate `workflow-log-output` before the next run.
- After R1/R2/M1 land, recheck validate `raw_status`, resolver `exit_class` and memory retrieve hit rate from the run rows.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 0 of 365 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
