<!-- workflow-log-analysis: window_start=2026-12-03T13:02:06Z window_end=2026-12-04T00:41:21Z run=47237957935 -->
## Executive Summary

- **Data gaps.** `coverage.repositories_truncated` lists **shubhodeep1/coding-workflows**: only part of its runs were listed (1,000 runs, `page_limit_reached: true`). No repository failed (`repositories_failed: []`). The full run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was **not mounted**, so no `errors/`, `slow/` or `recent/` step logs could be read. All evidence below comes from `analysis_context.json` (`failing_runs`, `slow_runs`, `recent_runs`, `log_summary`) and the current repository code.
- **The largest CI failure cluster is one step.** 11 of the 19 CI failures (58%) failed at `tests-hooks-and-orchestrator` → "Live .claude/ copies match their templates": 10 runs named `CI` between 14:43 and 22:07 UTC, plus `CI [pr:10252] [delta]` 47155975509. The analysis context drops the run `event`, so it can't say whether these were `main` pushes (strict parity) or PR runs (drift tolerated). Fix: carry `event` through the analysis-context builder (Reliability 3). Impact: decides whether `main` was red for about 7.4 h. Confidence: medium.
- **The collector does not retry HTTP/2 stream CANCEL.** 7 of 11 collector errors are `stream error: stream ID 1; CANCEL; received from peer`. `RETRY_MARKERS` in `scripts/collect_workflow_logs.py` (lines 83-93) has no marker for them, so they fail on the first attempt. Six failed runs lost their log archives (five coding-workflows CI failures and tele-funtoken 47235685899), and 47188978373 also lost its jobs list. Fix: add the markers (Reliability 1). Impact: up to 7 of 11 collector errors recovered. Confidence: high.
- **Deep-dive selection is spent on one failure signature.** At least 6 of the CI log slots that downloaded (at least 10 attempted) went to the same parity step. Nothing was collected for the 12 `Alert Inbox Intake` failures (48% failure rate), the 4 coding-workflows "Run reviewer models" failures, or implement 47122332008: all were `not_selected`. Fix: pick one run per failure signature first (Reliability 2). Impact: about 5+ more distinct failure signatures diagnosed per report. Confidence: high.
- **Alert Inbox Intake lost 12 of 25 records** at "Store alert record" (runs 47129864156 through 47129972231, all created 14:42:59 to 14:43:33). The reason token (`ALERT_INBOX store outcome=… reason=…`) goes only to stderr and none of these logs were collected. Fix: surface it as an annotation; bound 409 retries only if the reason is `conflict` (Reliability 4). Confidence: low on root cause, high on the gap.
- **Cost is concentrated in review_autofix.** It accounts for **$59.30 of $60.95 (97%)** of Claude spend and 55.06M of 55.06M OpenRouter tokens. The prompt-cache hit rate is healthy (`cache_hit_rate` 0.884, coverage 1.0). `BREAK_GLASS` and `CONTEXT_BUDGET_WARN` counts are both 0. No new cost recommendation passed the findings check. Confidence: high.

## Speed Optimizations

**Critical path.** CI runner wait dominates: `runner_wait_by_family.ci` p50 **1,967 s**, p95 **5,802 s** over 15 runs. Slow CI runs such as 47152743497 (8,686 s) and 47143046878 (7,947 s) are mostly queue. This is **not** re-recommended: #10580 already caps `tests-system-python` at `max-parallel: ${{ fromJSON(vars.CI_SYSTEM_PYTHON_MAX_PARALLEL || '16') }}` on this ref (`.github/workflows/ci.yml` line 4148). The cap is counted as "dropped: already fixed on this ref". The context does not show when #10580 merged relative to this window, so re-measure CI runner wait next window before acting again.

1. **Micro: stop starting a runner for check-failure triage on ` [delta]` and ` [sync-quick]` CI failures.**
   - **Evidence:** run 47228912733 (coding-workflows, `Internal: AI Check Failure Triage`, job `resolve-final-ci-pr`, 6 s) logged `FINAL_CI_TRIAGE outcome=skip reason=no_pr_in_run_name` for `RUN_TITLE` `CI [pr:10572] [delta]`. Delta-run failures in this window were 47223146349 and 47155975509.
   - **Root cause:** the job `if:` in `.github/workflows/internal-check-failure-triage.yml` (line 86) uses `startsWith(display_title, 'CI [pr:')`. The step regex at line 105 is anchored, `^CI\ \[pr:([1-9][0-9]*)\]$`, so every ` [delta]` and ` [sync-quick]` failure gets a runner and then skips. `agents.d/final-ci-delta.md` (line 9) also says "Check-failure triage still sees delta runs", which contradicts the regex.
   - **Exact change:** keep today's behaviour (delta failures are already answered with a full-suite dispatch by `final-ci-failed`) and filter at the job condition. Then correct the sentence in `agents.d/final-ci-delta.md`, and update any contract test that pins this `if:`.
     ```yaml
           startsWith(github.event.workflow_run.display_title, 'CI [pr:') &&
           !endsWith(github.event.workflow_run.display_title, ' [delta]') &&
           !endsWith(github.event.workflow_run.display_title, ' [sync-quick]')
     ```
   - **Estimated savings:** about 6 s of runner time and one queued job per delta or sync-quick failure (at least 2 seen in this window). The value is in runner-slot pressure (§26), not latency.
   - **Risk:** low. Behaviour is unchanged, because the step already skips these titles.
   - Finding check: new — no prior verdict in `analysis/recommendation-processing-report.md` for `FINAL_CI_TRIAGE` / `[delta]`; the anchored regex is present at `.github/workflows/internal-check-failure-triage.yml:105`.

## Cost Optimizations

No cost recommendation passed the findings check this window. Cost drivers, for the record:

| Driver | Evidence | Note |
|---|---|---|
| review_autofix Claude spend | $59.30 of $60.95; 23 of 27 Claude calls | tele-funtoken alone: $57.98 over 25 calls. Per-run examples: 47123362257 $13.87, 47133786194 $12.50, 47230282039 $11.07, 47157295293 $10.38 |
| Claude cache writes | 6.85M writes vs 30.55M reads (81.7% read share) | About 280-340k writes per Claude call. This is consistent with multi-turn agent sessions that grow their context (inference), not proven fragmentation. |
| OpenRouter | 55.06M total: 48.38M cache read, 4.64M prompt, 0.32M completion; 39 calls | Hit rate 0.884 |
| Semble context | 8 queries, 115,516 bytes (about 14.4 KB per query), 60 sources, `static_dup_bytes_total` 0 | About 14 KB against about 0.9-1.0M OpenRouter prompt tokens per review run (e.g. 47157295293: 1,020,720). Semble adds focused, non-duplicated context at negligible size. |
| Serena | 0 queries, 0 response bytes, 0 probes | Not exercised anywhere, so there is no replacement value or noise to assess. |
| Spend on failed or cancelled review runs | 47234070677 $2.12 + 1.21M OR tokens; 47192906041 $1.56 (cancelled at "Run reviewer models"); 47179860181 $0.85 + 114k OR | See Reliability 2: these signatures have no collected root cause. |

Dropped, previously decided: prompt-prefix reordering ("rejected as under-specified", report line 1345; stable prefix "already-implemented", lines 1291 and 1313); supersession and cancellation diagnostics (rejected, line 1286).

## Reliability Improvements

1. **Retry HTTP/2 stream CANCEL in the collector, and widen the jobs-fetch backoff.**
   - **Failure evidence:** 11 collector errors in total.
     - Logs scope, `stream error: stream ID 1; CANCEL; received from peer` (6): 47228899326, 47205457252, 47152743497, 47143046878, 47162162159 (coding-workflows) and 47235685899 (tele-funtoken).
     - Jobs scope (5): 4 × `gh: Server Error (HTTP 502)` (47219064037, 47178462398, 47116453284, 47115838634) and 1 × stream CANCEL (47188978373).
     - Five failing CI runs therefore have `log_download_status: failure` and no step logs. Three more failing runs (47219064037, 47115838634, 47188978373) have `failure_point: {null, null}`; the fourth jobs-502 failure, 47178462398, has the same null failure point.
   - **Root cause category:** telemetry transport. `RETRY_MARKERS` (lines 83-93) holds rate limit, timeout, connection, 502/503/504, but nothing matches `stream error` or `received from peer`. Both `gh_api_json` (line 712) and the `_fetch_run_log_archive` loop (lines 1241-1255, through `_is_retryable_log_archive_exception`) therefore raise on the first attempt. The 502s were retried, but `gh_api_json` defaults to `retries=3, backoff_seconds=1.0`, which gives sleeps of 1 s and 2 s: a 3 s window that a 502 burst outlasted.
   - **Exact fix:**
     ```python
     RETRY_MARKERS = (
         "rate limit", "secondary", "timeout", "timed out", "connection",
         "temporarily unavailable", "502", "503", "504",
         "stream error", "received from peer",  # HTTP/2 RST_STREAM CANCEL from api.github.com
     )
     ```
     Then raise `backoff_seconds` for the jobs-scope `gh_api_json` call to 5.0 (sleeps of 5 s and 10 s). Add a test next to the existing `LOG_ARCHIVE_FETCH_BACKOFF_SECONDS` cases in `tests/test_collect_workflow_logs.py` (around lines 2028 and 2146).
   - **Expected impact:** up to 7 of 11 errors recovered whenever the CANCEL is transient. Whether a retry actually succeeds on very large CI archives is an inference; the logs scope already caps attempts at `LOG_ARCHIVE_FETCH_RETRIES = 3`.
   - **Rollback / fail-open:** the change is additive. After the last attempt the collector raises the same error and records the same `errors[]` row as today.
   - Finding check: new — no `stream error`, `RST_STREAM` or `RETRY_MARKERS` verdict in the processing report; the markers are absent at `scripts/collect_workflow_logs.py:83-93`.

2. **Spread deep-dive log slots across failure signatures before taking more runs of the same signature.**
   - **Failure evidence:** at least 6 downloaded CI log slots (47153382644, 47176331990, 47214004555, 47211298997, 47201445686, 47223146349) went to "Live .claude/ copies match their templates" or same-family CI steps, and four more attempted downloads of the parity step failed. Meanwhile these signatures got no logs:
     - all 12 `Alert Inbox Intake` failures (`store` → "Store alert record"), `log_download_status: not_selected`;
     - `review / codex-agent` → "Run reviewer models" in coding-workflows 47130749486, 47166598669 and 47133101520;
     - `implement / implement` → "Run Codex implementation" in 47122332008;
     - `tests-system-python (0)` in 47173161351.
   - **Root cause:** `select_notable_runs_for_logs` (`scripts/collect_workflow_logs.py` lines 1707-1713) orders `failed_runs` only by creation time, newest first. A recent repeating failure therefore fills the cap (the "deep-dive top-15" mentioned at `scripts/analyze_workflow_logs.py` line 242), and older distinct failures fall off.
   - **Exact fix:** inside the failed bucket, first take the newest run for each `(repository, workflow_family, failure_point.job_name, failure_point.step_name or terminal_step)`, then append the remaining failures in the current newest-first order. No new API calls (the jobs are already fetched for failing runs). The success reserve and the retried and slow buckets stay unchanged.
   - **Expected impact:** in this window at least 5 more distinct failure signatures would have had logs, for the same `max_log_runs`.
   - **Rollback / fail-open:** a pure ordering change. A run whose failure point is null keeps its current position.
   - Finding check: new — the only prior verdict on this function is the success-sample reserve (applied, line 2263), which does not cover failure-signature diversity; the newest-first ordering is present at lines 1707-1713.

3. **Carry `event` (and `root_failure_class`) into the analysis context, so `main`-push parity failures can be told apart from PR failures.**
   - **Failure evidence:** 10 `CI` runs failed at "Live .claude/ copies match their templates" between 14:43 and 22:07 UTC: 47129948107, 47143046878, 47152743497, 47153382644, 47162162159, 47176331990, 47201445686, 47205457252, 47211298997 and 47214004555. In between, `CI` 47160548511 succeeded (17:16). In `.github/workflows/ci.yml` (lines 1013-1021), `CLAUDE_PARITY_PR_BASE_SHA` tolerates drift only in PR CI; push runs are strict. The live-copy sync holds pipeline-authored template changes (for example `ai/issue-*` heads, `pipeline_branch` in `tests/test_claude_template_live_parity.py`) for a human-merged draft. Repeated push-mode failures would therefore mean a held sync left `main` red (inference: unverified without the event or the logs).
   - **Root cause:** the collector writes `row["event"]` (`scripts/collect_workflow_logs.py` line 1539) and `root_failure_class` (line 1523), but `_normalized_run_view` in `scripts/analyze_workflow_logs.py` (lines 228-240) drops both.
   - **Exact fix:** in `_normalized_run_view`, add `event`, validated against `^[a-z_]{1,40}$` and otherwise `None`. Pass `root_failure_class` through using the same `RUN_DIAGNOSTIC_FIELD_MAX_CHARS` bound as the other diagnostic fields.
   - **Expected impact:** the next report can say whether `main` stayed red waiting on a held sync PR, or whether PRs were committing live-only `.claude/` edits (as 47155975509 for PR 10252 suggests). No API cost.
   - **Rollback / fail-open:** the fields are additive and missing fields stay `None`.
   - Finding check: new — no verdict for carrying `event` or `root_failure_class` into the analysis context; both are absent from `_normalized_run_view` at `scripts/analyze_workflow_logs.py:228-240`.

4. **Alert Inbox Intake: surface the store reason, then bound 409 retries only if the reason is `conflict`.**
   - **Failure evidence:** family `alert_inbox_intake` had 25 runs, 12 failures (failure rate 0.48), all at `store` → "Store alert record". Run IDs: 47129864156, 47129873157, 47129889649, 47129895063, 47129900523, 47129910816, 47129925523, 47129937088, 47129948120, 47129958270, 47129963597, 47129972231, all created 14:42:59-14:43:33. Their durations (183-705 s) match the family's runner wait (p50 305 s, p95 687 s), so the store itself failed quickly after the runner started.
   - **Root cause category:** unknown. `scripts/alert_inbox_store.sh` exits 1 for `rejected` (for example `source_repo_not_allowed`) as well as `failed` (for example `conflict` after 3 × 409 retries at 2-8 s spacing, lines 239-244). The reason token goes only to stderr (line 40), and no logs were collected.
   - **Exact fix:**
     - Step 1, diagnostic: in `_alert_inbox_store_log`, also print `::error title=ALERT_INBOX::outcome=<o> reason=<r>` when the outcome is `failed` or `rejected`. Both values are fixed tokens or regex-checked (`^[a-z_]{1,40}$`), so no payload text leaks.
     - Step 2: if the annotations show `reason=conflict`, raise the 409 bound from 3 to 6 with the same jittered growth (2·n + 0-2 s, about 50 s worst case, well inside `timeout-minutes: 5`).
   - **Expected impact:** step 1 makes every future failure self-describing in the run UI. If the burst losses were conflicts, step 2 recovers most of the 48% failure rate (inference).
   - **Rollback / fail-open:** step 1 is additive. Step 2 is unchanged when nothing conflicts, and the "Notify store failure" Telegram path stays as it is.
   - Finding check: new — no `alert_inbox` verdict in the processing report; the reason is stderr-only at `scripts/alert_inbox_store.sh:40` and the retry bound of 3 is at line 239.

**`BREAK_GLASS` and `CONTEXT_BUDGET_WARN`:** 0 and 0 in every family and run, so there is no rubric or prompt-size pressure.

**Semble and Serena fallbacks:**
- `SEMBLE_FALLBACK` 49 in total. 48 are `semble_contract_test_fallbacks`: 4 per CI run across 12 parsed CI runs, from contract tests exercising the fail-open path. They are healthy and not a broken rollout.
- 1 is a runtime fallback, in tele-funtoken implement 47232364631 (from the run's `cost_telemetry`; its `log_summary` could not see Semble lines). It was a rare fail-open and the run succeeded.
- `SERENA_PROBE` and `SERENA_FALLBACK`: 0, so there is nothing to tell apart.

## AI Memory Health

No `AI_MEMORY_TELEMETRY:` lines were available. The run-logs directory is not mounted, and every `log_summary` that mentions it says none were visible in its truncated log (for example 47236979390, 47234713711, 47230282039). Retrieve hit rate, `estimated_tokens` against budget, the `keyword_method` mix, `fail_open` and `enabled:false` entries, and push retries cannot be computed for this window.

1. **Verify emission from the existing `runs[].ai_memory` summary in `workflow_log_report.json`** (`_copy_ai_memory`, applied as M1 of 11-28-2 in report line 2307) on the next run where `workflow-log-output` is present. If it is empty for review, implement or plan runs that have deep-dive logs, open a defect against emission rather than adding new telemetry.
   - Finding check: unverified — the run-logs directory and the `workflow_log_report.json` run rows are not readable in this sandbox, so emission cannot be confirmed or refuted; the prior M1 verdict is `applied`.

## GH API Call Audit

**Observed signals** (from `log_summary` only):
- `GH_PAT_BUDGET … workflow=review_autofix_sweep job=sweep … calls_in_job=42 paginated_in_job=15 calls_by_token=pat:35,github_token:7` in both 47228037940 (23:30, `remaining=3515`) and 47232689422 (00:01, `remaining=1348`, same `reset=1796343038`). About **3,650 of 5,000** PAT units were used in the 51 minutes before that reset (about 73% with roughly 9 minutes left), from all callers combined. The sweep's own share cannot be separated out.
- The heal intake job in 47228912754 used 6 calls (`pat:6`) with no 429.
- tele-funtoken review 47230282039 reported `remaining=4303` on a separate rate-limit window (a different `reset`).
- No HTTP 429 or secondary-limit events appear in any visible summary.

1. **The sweep lists active runs once per workflow per status (`queued`, `in_progress`, `pending`).**
   - **Evidence:** 42 calls per tick, 15 of them paginated (47228037940, 47232689422). `.github/workflows/review_autofix_sweep.yml` lines 527-538 loop `for status in queued in_progress pending` around `gh_api_retry --paginate … actions/workflows/${workflow}/runs`.
   - **Root cause:** the runs API has no multi-status filter, so the code pays 3 × W listings.
   - **Exact change:** make one `--paginate` listing per workflow with `-f created=">=<stale_cutoff_iso>"` (no status filter), then filter `status ∈ {queued, in_progress, pending}` in the existing jq reduce. Keep the 404 and `AUTOFIX_SWEEP_SNAPSHOT_INCOMPLETE` handling per listing. Add a page-boundary test: a run created before the cutoff that is still `pending` must still be seen, so set the cutoff to the longer of the stale cutoff and the review job timeout.
   - **Estimated reduction:** 2 × W listing calls per tick, roughly two thirds of the snapshot calls (inference: W is not logged).
   - **Rate-limit risk reduction:** modest; it lowers PAT draw during the high-usage periods seen above.
   - Finding check: new — the prior verdict is `API-002` under "VALID-BUT-RISKY" (report line 627: changes fan-out and page-boundary behavior), not a rejection; the per-status loop is still present at lines 527-538, and this window shows the budget at about 73% used before reset.

Batched-helper cross-check (§14): no new per-item `gh` calls are proposed. The collector changes (Reliability 1-3) add retries only after a transient error, and no new endpoints.

## Prompt Cache & Memory System

- **Overall:** `cache_hit_rate` **0.884** (`cache_hit_rate_coverage` 1.0, `or_usage_unavailable_calls` 0). By repository: tele-funtoken 0.891, coding-workflows 0.594.
- **Per run (review_autofix):**

  | Run | Repository | cache_hit_rate |
  |---|---|---|
  | 47157295293 | tele-funtoken | 0.955 |
  | 47117380775 | tele-funtoken | 0.890 |
  | 47123362257 | tele-funtoken | 0.863 |
  | 47230282039 | tele-funtoken | 0.747 |
  | 47133786194 | tele-funtoken | 0.747 |
  | 47234070677 | coding-workflows | 0.647 |
  | 47179860181 | coding-workflows | **0.0012** (1 OR call: 106,034 prompt tokens, 128 cached) |

  The 47179860181 outlier is a single cold call on a run that failed at "Run reviewer models". One occurrence does not show a fragmentation pattern.
- **Claude:** 30.55M read and 6.85M write tokens (81.7% read share). There is no `CONTEXT_BUDGET_WARN` pressure (0 occurrences).
- **Semble:** 8 bootstraps, 0 failed, 0 unused, 732,953 ms in total (about 91.6 s each); `static_dup_bytes_total` 0. The bootstrap latency is known, but the only proposed fix (restoring the pickle index from actions/cache) was rejected twice as unsafe deserialization (S1 of 11-28-2, line 2296; Speed 2 of 12-02-2, line 2326) and is not re-raised.
- **Consumer orchestrate polls:** they show `SEMBLE_ENABLED: true`, `SEMBLE_AVAILABLE: false`, `SEMBLE_BOOTSTRAP_MODE: lazy` (bitsafe.io 47233749083, fun-token-multi-chain 47234713711). The poller makes no queries, so this is expected lazy fail-open.

No new prompt-cache recommendation passed the findings check (prefix reordering: rejected, line 1345).

## Orchestrator Health

- **Polling is stable.** `orchestrate_poll` had 367 runs: 349 succeeded, 0 failed, and 18 were cancelled by concurrency replacement (the cancellation diagnostics proposal was rejected, line 1286). Duration p50 317 s, p95 1,038 s. Internal polls in coding-workflows run longer: 47231130278 took 833 s with about 90 s runner wait, and 47229166535 took 874 s with about 113 s runner wait.
- **The autopilot chain worked end to end in tele-funtoken:**
  - clarify 47230898835 (23:49:53, 258 s);
  - plan 47231409017 (23:53:16, 438 s, `/answer [auto-answered-by-clarify]`, `sign-automated-approval` ran);
  - implement 47232364631 (23:59:51, 1,572 s, `/approved [auto-approved-by-plan]`, engine `claude`).

  Issue to implemented change took about 37 minutes.
- **Judge, merge train and heal intake are healthy.** Unblock-judge dispatch: 63 of 63 succeeded. Merge train in fun-token-multi-chain 47228059657: `MERGE_TRAIN_RELEASE_SUMMARY examined=0 released=0 … dispatch_failed=0`, `MERGE_LEASE … outcome=no_waiter reason=lease_free`. Heal intake 47230316431: `heal_scope_recovery outcome=scan reason=listed count=0`.
- **Final-CI loop:** PR 10572 failed full CI at `tests-heal-plan-and-validation` → "Check-failure triage workflow security tests" (47223146349 delta, 47228899326 full). Its review run 47234070677 then failed after the merge-topology gate. That is the expected gate behaviour on a genuinely failing PR; check-failure triage skipped the delta run (Speed 1).
- **Indicators to track:**
  - `FINAL_CI_TRIAGE outcome=skip reason=no_pr_in_run_name` count, which should drop to 0 after Speed 1;
  - `ALERT_INBOX store outcome=failed|rejected` annotations (Reliability 4);
  - `CLAUDE_LIVE_SYNC … held` alerts against CI parity failures by `event` (Reliability 3);
  - `GH_PAT_BUDGET remaining` at sweep end.

No new orchestrator recommendation; the actionable items are listed in the sections above.

## Pipeline Flow Bottlenecks

**Where the time and failures go, by stage:**

- **Queueing (largest share):**
  - CI runner wait: p50 1,967 s, p95 5,802 s (15 runs).
  - review_autofix: p50 71 s, p95 1,130 s.
  - alert_inbox_intake: p50 305 s, p95 687 s.
  - orchestrate_poll, implement and workflow_integrity: about 0-27 s.
  - CI wall time p95 is 6,134 s against p50 644 s. Mitigation on this ref is #10580 (`max-parallel` 16), so this is dropped as already fixed. Re-measure next window.
- **Compute:**
  - review_autofix `wall_clock_p50_ms` 2,417,500 and `p99` 3,505,470 (12 runs with telemetry). For example, 47230282039 ran its `codex-agent` job for about 37 min.
  - Implement: 47232364631 took 1,572 s; 47215032830 took 4,326 s and ended in `pre_runner_failure` with an empty log archive.
- **Retry:** only two reruns (`run_attempt: 2`): CI 47178462398 and review 47178478420.
- **Merge and conflict:** no resolver or conflict-heal telemetry was visible in this window.
- **Skipped-run noise:** check_failure_triage 112 of 116, workflow_failure_heal 153 of 155, integration_pr_readiness 70 of 70, clarify, plan and implement wrappers 84/73/72 non-success. This is already covered by `docs/plans/reduce-actions-run-volume-plan.md`, and the earlier "gate phase workflows before dispatch" proposal was rejected (line 1528). Not re-raised.

**Fixes, in order of end-to-end impact:**

1. Diversify deep-dive selection, so the top failure modes (alert inbox, reviewer models) get diagnosed (Reliability 2).
   Finding check: new — see Reliability 2.
2. Carry `event` into the context so the parity cluster can be confirmed or ruled out as main-red time (Reliability 3).
   Finding check: new — see Reliability 3.
3. Collector stream-CANCEL retry (Reliability 1).
   Finding check: new — see Reliability 1.
4. Alert-inbox reason annotation (Reliability 4).
   Finding check: new — see Reliability 4.
5. Triage delta filter (Speed 1).
   Finding check: new — see Speed 1.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Bottlenecks:** CI runner queue (p50 1,967 s); review_autofix compute (several runs over 3,000 s, e.g. 47117723583 at 4,925 s).
- **Failure modes:**
  - CI parity step (10 `CI` runs);
  - Alert Inbox Intake store (12);
  - "Run reviewer models" (47130749486, 47166598669, 47133101520, 47179860181);
  - `pre_runner_failure` (47207899232 review, 47215032830 implement).
- **Cost:** $2.97 Claude over 2 calls in the runs with telemetry; 1.33M OpenRouter tokens.
- **Partial run list:** 1,000 runs, `page_limit_reached`.
- **Top 3 actions:**
  1. Diversify failed-run log selection by failure signature (Reliability 2).
     Finding check: new — `select_notable_runs_for_logs` orders failures newest-first only (`scripts/collect_workflow_logs.py:1707-1713`); no prior verdict.
  2. Carry `event` and `root_failure_class` in `_normalized_run_view` (Reliability 3).
     Finding check: new — the fields are dropped at `scripts/analyze_workflow_logs.py:228-240`; no prior verdict.
  3. Annotate the `ALERT_INBOX` store reason (Reliability 4).
     Finding check: new — the reason is stderr-only at `scripts/alert_inbox_store.sh:40`; no prior verdict.

### shubhodeep1/tele-funtoken-msg-scoring
- **Bottlenecks:** review runs of 2,252-3,368 s (47230282039, 47157295293).
- **Failure modes:**
  - review `pre_runner_failure` 47167797461 (3,519 s);
  - "Run reviewer models" cancelled after spend (47192906041, $1.56; 47131160282; 47142274215);
  - ruff `S110/S112` gate 47230281060. That gate worked as designed: a green rerun followed at 47235685899.
- **Cost drivers:** $57.98 Claude over 25 calls (95% of all Claude spend); 53.7M OpenRouter tokens; cache hit rate 0.891.
- **Top actions:**
  1. Collector stream-CANCEL retry. The log for 47235685899 was lost to it (Reliability 1).
     Finding check: new — `RETRY_MARKERS` lacks `stream error` / `received from peer` (`scripts/collect_workflow_logs.py:83-93`); no prior verdict.

### shubhodeep1/fun-token-multi-chain
- 97 of 97 runs succeeded; p50 230 s, p95 419 s. Poll 47234713711 waited about 106 s for a runner. No failures, so no prioritized actions.

### shubhodeep1/binance-blessings
- 66 of 66 succeeded; p50 316.5 s, p95 653 s. No prioritized actions.

### shubhodeep1/bitsafe.io
- 67 of 67 succeeded; p50 204 s, p95 473 s. No prioritized actions.

### shubhodeep1/fbc_shutdown
- 67 of 67 succeeded; p50 136 s, p95 460 s. No prioritized actions.

### shubhodeep1/mongo-explorer
- 63 of 63 succeeded; p50 137 s, p95 446 s. Poll 47236979390 ran about 112 s inside a 538 s duration; the rest is likely runner wait (inference from its `log_summary`). No prioritized actions.

### shubhodeep1/multi-user-ai-agent
- 65 of 65 succeeded; p50 196 s, p95 331 s. No prioritized actions.

## Metrics Appendix

**Run outcomes**

| Scope | Runs | Success | Failure | Cancelled | Other | p50 s | p95 s |
|---|---|---|---|---|---|---|---|
| All | 1,787 | 1,020 | 44 (2.46%) | 29 | 694 | 79 | 1,449 |
| coding-workflows (truncated) | 1,000 | 392 | 39 (3.9%) | 23 | 546 | 9 | 2,423.5 |
| tele-funtoken-msg-scoring | 362 | 203 | 5 (1.38%) | 6 | 148 | 49 | 972.1 |
| fun-token-multi-chain | 97 | 97 | 0 | 0 | 0 | 230 | 419.2 |
| binance-blessings | 66 | 66 | 0 | 0 | 0 | 316.5 | 653.3 |
| bitsafe.io | 67 | 67 | 0 | 0 | 0 | 204 | 473.2 |
| fbc_shutdown | 67 | 67 | 0 | 0 | 0 | 136 | 459.8 |
| mongo-explorer | 63 | 63 | 0 | 0 | 0 | 137 | 446.2 |
| multi-user-ai-agent | 65 | 65 | 0 | 0 | 0 | 196 | 331.2 |

**Key families**

| Family | Runs | Fail | Fail rate | p50 s | p95 s | Runner wait p50 / p95 s |
|---|---|---|---|---|---|---|
| ci | 73 | 19 | 26.0% | 644 | 6,134 | 1,967 / 5,802 |
| review_autofix | 215 | 10 | 4.65% | 187 | 3,309 | 71 / 1,130 |
| alert_inbox_intake | 25 | 12 | 48.0% | 214 | 686 | 305 / 687 |
| implement | 83 | 2 | 2.4% | 2 | 1,955 | 2 / 27 |
| orchestrate_poll | 367 | 0 | 0% | 317 | 1,038 | 0 / 0 |
| lint_exception_handling | 13 | 1 | 7.7% | 90 | 390 | 1 / 1 |

**Cost and cache**

| Metric | Value |
|---|---|
| `cache_hit_rate` (usage-available, coverage) | 0.883847 (1.0) |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 52,000 / 6,028,480 (113 samples) |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Claude calls / cost | 27 / $60.95 |
| Claude input / output / cache read / cache write tokens | 334 / 160,532 / 30,546,142 / 6,853,567 |
| OR calls / total / prompt / completion | 39 / 55,057,916 / 4,635,770 / 322,518 |
| OR cache read / write | 48,378,194 / 1,721,993 |
| Codex calls | 0 |

**Semble and Serena**

| Metric | Value |
|---|---|
| Semble query calls / bytes / sources | 8 / 115,516 (about 14.4 KB per query) / 60 |
| Semble `static_dup_bytes_total` | 0 |
| Semble bootstraps (failed / unused) / total ms | 8 (0 / 0) / 732,953 |
| Semble fallbacks (contract-test / runtime) | 49 (48 / 1) |
| Serena query / fallback / tool calls / response bytes | 0 / 0 / 0 / 0 |
| MCP availability, Serena | `probe_ok` 0, `probe_failed` 0, `probe_skipped` 0 |
| Other MCP servers observed | none |

**GH API**

| Source | Calls | Paginated | By token | Budget |
|---|---|---|---|---|
| review_autofix_sweep 47228037940 | 42 | 15 | pat:35, github_token:7 | remaining 3,515 |
| review_autofix_sweep 47232689422 | 42 | 15 | pat:35, github_token:7 | remaining 1,348 (same reset) |
| heal intake 47228912754 | 6 | 1 | pat:6 | remaining 4,999 |
| Collector errors | 11 | — | 7 stream CANCEL, 4 HTTP 502 | — |

**Findings check**

| Status | Count |
|---|---|
| new | 6 |
| recurring | 0 |
| reopened | 0 |
| unverified | 1 |
| dropped: already fixed on this ref | 1 (CI system-python fan-out cap, #10580) |
| dropped: previously decided | 6 (Semble index cache; post-job submodule warning; phase-wrapper or skipped-run gating; prompt-prefix reordering; cancellation diagnostics; `pre_runner_failure` collector fields) |

Counts are unique recommendations; per-repo actions repeat them.

**Data gaps**
- `/home/runner/work/_temp/workflow-log-output` is not mounted, so no step logs were read. Re-raising "restore the full-log archive" was already rejected (line 2285).
- coding-workflows run listing is truncated at 1,000 runs.
- The run `event` is not in the analysis context.
- Logs for 6 runs were lost to stream CANCEL, and jobs lists for 5 runs to 502 or CANCEL.
- No `AI_MEMORY_TELEMETRY` was available.
- `reviewer_findings`: 215 review runs, 0 with lines.
- `analysis/recommendation-processing-report.md` was readable.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 0 of 215 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| No REVIEWER_FINDINGS lines in the window | - | - | - | - | - |
