<!-- workflow-log-analysis: window_start=2026-12-27T12:38:55Z window_end=2026-12-28T00:26:58Z run=52194925043 -->
## Executive Summary

- **Data gaps.** `shubhodeep1/coding-workflows` is **truncated**: the collector hit its page limit (`page_limit_reached: true`), so only 1,000 of its runs are listed. No repository **failed**. The deep-dive run-logs folder (`/home/runner/work/_temp/workflow-log-output`) was not mounted in this sandbox. Every claim below therefore rests on `analysis_context.json` rows, the `log_summary` fields and the current code on this ref. Confidence is **medium** throughout.
- **PR #12246's conflict resolver failed twice on the same head and nothing records why the pre-push gate was "unverified".** Runs 52183287144 (`prov_reason=prepush_retry`) and 52188163045 (`prov_reason=prepush_unverified`) both ran on head `a830889a28a8`. Together they spent 2,728 s in the step "Run Codex resolver, validate, stage, commit" and $2.90 of Claude spend before the PR was parked. The gate already logs its reasons, but the collector does not carry them into `resolver_terminal`, and one branch that sets `unverified` logs nothing at all. Fixing this is diagnostic-only; it makes the costliest failure class in this window diagnosable without reading logs (R1). Confidence **high** on the evidence, **medium** on root cause.
- **A full-history checkout hung for about 60 minutes in CI.** In run 52168288080 (`CI [pr:12294] [delta]`), job `tests-main-delta`, the step "Checkout repository" took 3,598 s and the run ended `cancelled` at 3,716 s. A step-level timeout would free the runner slot and fail fast so the run can be retried (S1). Expected saving is about 45 minutes of runner time and PR latency per occurrence. Confidence **medium**: one occurrence in this window.
- **Step timing is missing for slow runs that succeed.** The collector fetches jobs only for failed or cancelled runs (`scripts/collect_workflow_logs.py:4293`). As a result, none of the roughly 85 successful `slow_runs` carry `slowest_step` or runner-wait data. Examples are 52178685336 (review, 4,305 s), 52176004530 (CI, 6,308 s) and the tele-funtoken poller ticks of 1,600–2,737 s. Fetching jobs for a bounded top-N of slow runs costs at most 20 extra API calls per collection (S2). Confidence **high**.
- **AI-memory retrieves take about 32 s, and the cause can't be attributed from the collected data.** Retrieve durations were 31,596 / 32,205 / 33,688 ms, including one with `keyword_method=plain`, so the LLM keyword step is not the whole story. The emitter already writes `select_duration_ms`, but the collector keeps only the total `duration_ms` max. Adding a select-time max shows whether the branch read or the selection is slow (M1). Confidence **medium**.
- **Spend is concentrated in review.** Total Claude spend was $37.31 over 37 calls, with a 0.905 cache-hit rate. `review_autofix` accounted for $22.45 (60%), and one run, 52191705932, cost $12.66 with a 0.706 Claude cache-hit rate and 1.76 M cache-write tokens. No new cost change passes the findings check: prompt-cache layout and instrumentation were decided earlier. Confidence **high** on the numbers.

## Speed Optimizations

**S1 — Bound the `tests-main-delta` full-history checkout with a step timeout (critical-path win)**
- **Evidence:** Repo `shubhodeep1/coding-workflows`, run 52168288080 (`CI [pr:12294] [delta]`), `failure_point` job `tests-main-delta`, step "Checkout repository". `slowest_step` = 3,598 s and the run took 3,716 s, conclusion `cancelled`.
- **Root cause (inference):** The checkout at `.github/workflows/ci.yml:5807-5812` uses `fetch-depth: 0` and has no step `timeout-minutes`. The job timeout is 60 minutes on the droplet route and 20 otherwise (line 5785). A stalled clone on a droplet therefore holds the slot until the job timeout cancels it, which matches 3,598 s ≈ 60 minutes.
- **Exact change:** Add `timeout-minutes: 15` to the "Checkout repository" step of `tests-main-delta`. First check `tests/test_ci_job_split_contract.py`, which requires every worker job to keep the same setup steps. If that test compares step keys, apply the same step timeout to the matching worker-job checkouts and update the test in the same PR.
- **Estimated savings:** About 45 minutes of runner slot and PR latency per stalled checkout, because the failure surfaces at 15 minutes instead of 60.
- **Risk:** Low. A full-history clone that is slow but still progressing past 15 minutes would now fail; the normal clone time can't be measured from this window. Rollback is to delete the key.
- Finding check: reopened — the 12-24 "Not recommended (delta checkout failure in run 51441735944)" row was rejected because "the doc proposes no change". This window shows a 3,598 s checkout hang in 52168288080, and this item proposes a concrete change.

**S2 — Collect jobs (and so `slowest_step` and runner wait) for a bounded top-N of slow successful runs (diagnostic)**
- **Evidence:** In `slow_runs`, all successful rows have `jobs_fetch_status: not_required` and no `slowest_step`. Examples: 52178685336 (Internal: AI Review & Autofix, 4,305 s), 52169031268 (4,167 s), 52184213497 (4,144 s), 52176004530 (CI, 6,308 s), and the tele-funtoken poller ticks 52134299594 (2,737 s), 52130580841 (2,377 s) and 52191905088 (1,532 s, about 24 minutes inside a single `poll` step per its `log_summary`). `runner_wait_by_family` is built from only 10 CI, 4 review and 13 poll runs.
- **Root cause:** `scripts/collect_workflow_logs.py:4290-4293` calls `list_jobs_for_run` only when the conclusion is `failure` or `cancelled`.
- **Exact change:** Also fetch jobs for runs already chosen into the slow-run selection, capped by a new collector argument with a default (for example `--slow-jobs-max`, default 20). The fetch fails open: an error sets `jobs_fetch_status=failure` exactly as the failure path does today.
- **Estimated impact:** At most 20 extra REST calls per collection. In return, the latency attribution for the slowest 5% of runs becomes visible. This is a prerequisite for any further poll-tick or review-latency work.
- **Risk:** Low. The change is collector-only and makes no workflow change.
- Finding check: recurring — 12-24 S1 (`slowest_step`, PR 11963) was applied, and the 12-23-2 O2 `POLL_TICK_SUMMARY` rejection relied on it. In this window no successful slow run carries `slowest_step`, including 52191905088, whose `log_summary` reports "no per-step breakdown".

## Cost Optimizations

No new cost change passes the findings check in this window. The measured picture:

- **Model spend:** $37.31 across 37 Claude calls, 426 turns, 256,100 output tokens, and 34.9 M cache-read versus 3.66 M cache-write tokens (Claude cache-hit 0.905). `review_autofix` is $22.45 (21 calls, hit rate 0.850). Run 52191705932 alone is $12.66: 12 Claude calls, 1,763,594 cache-write tokens, hit rate 0.706, and an OpenRouter `cache_hit_rate` of 0.565 over 10 calls. Prompt-cache layout and instrumentation were decided earlier (report rows 2287/2570), so no layout change is proposed here.
- **Avoidable reruns:** The two PR #12246 resolver runs cost $1.25 + $1.65 = $2.90, with 12 + 24 turns, and both ended `exit_class=provenance`. Whether the second run was avoidable depends on why the gate was `unverified`, which R1 captures. The retry policy itself (`RESOLVER_PROVENANCE_RETRY_MAX`) was deferred pending two weeks of data (12-24 C1 follow-up), so it is not re-proposed.
- **Semble:** 7 queries returned 281,488 bytes (about 40.2 KB per query) with 45 sources and `static_dup_bytes=0`. That is contribution without duplicated static context, so Semble is not adding noisy bytes. Bootstrap cost is 282,000 ms over 7 bootstraps (about 40 s each; tele-funtoken 81.7 s). The bootstrap/index cache was decided earlier.
- **Serena:** No `SERENA_QUERY` lines (`SERENA_ENABLED: false` in the review `log_summary` rows), so there is no replacement value to assess.
- **Context budget:** `context_budget_warn_count=0` and `break_glass_count=0` in every family, so there is no prompt-size pressure signal.

## Reliability Improvements

**R1 — Carry the resolver pre-push gate's `unverified` reasons into `resolver_terminal`, and log the one silent `unverified` branch**
- **Failure evidence:** `coding-workflows`, PR #12246, job `review / codex-agent`, step "Run Codex resolver, validate, stage, commit":
  - Run 52183287144: `resolver_terminal` `exit_class=provenance prov_reason=prepush_retry`, base `9315b2056e58`, step 1,321 s.
  - Run 52188163045: same head `a830889a28a8`, base `f757761f2c5d`, `prov_reason=prepush_unverified`, step 1,407 s. `root_failure_class=conflict_resolver_failed`.
- **Root-cause category:** Diagnosability gap. `_resolver_combined_resolution_gate` (`scripts/review_conflict_resolve.sh:4578-4581`) maps any non-`pass` gate status to `prepush_*`. The first unverified gate on a head retries; the second parks (lines 4638-4652).
  - The gate's reasons are already logged as `PREPUSH_TEST_GATE phase=resolver_detail ... unverified_reasons=` (line 1823), but `RESOLVER_TERMINAL_TAIL_KEYS` in `scripts/collect_workflow_logs.py:227` holds only `fp_tier, integration_sync, head, base, prov_reason`.
  - The `mkdir -p "${gate_dir}"` failure branch (lines 1529-1531) sets `_resolver_prepush_gate_status=unverified` and logs nothing.
- **Exact fix:**
  1. Add `echo "PREPUSH_TEST_GATE phase=resolver outcome=skipped reason=gate_dir" >&2` before the return at line 1531, matching the `step_budget` line at 1525.
  2. In the collector, parse the last `PREPUSH_TEST_GATE phase=resolver_detail` line of the run. Store its `unverified_reasons` as a bounded list on the `resolver_terminal` row (`prepush_unverified_reasons`, tokens matching `[a-z_]{1,64}`, at most 5), passed through by `scripts/analyze_workflow_logs.py`.
- **Expected impact:** No change in failure rate by itself. Every `prepush_unverified` / `prepush_retry` park can then be attributed to an infrastructure reason or a test reason, which decides whether the 12-24 retry-cap follow-up should go ahead.
- **Rollback / fail-open:** Both parts are log-only or collector-only, and the parser returns nothing on a malformed line.
- Finding check: new — related rows 12-23-2 R1 (`prov_reason=`, PR 12074) and 12-24 C1 (`RESOLVER_PROVENANCE_RETRY`, PR 11964) are applied and cover the outcome, not the gate reason. The silent branch is present at `scripts/review_conflict_resolve.sh:1529-1531` on this ref.

**R2 — Add a `root_failure_class` fallback from `UPDATER_PR_VERIFY outcome=rejected reason=` for the updater verify job**
- **Failure evidence:** `shubhodeep1/binance-blessings`, run 52122715234 (AI Update Workflows), job `update / verify`, step "Fetch and verify attested release" (92 s), conclusion failure, and no `root_failure_class` on the row.
- **Root-cause category:** Collector gap. The step at `.github/workflows/update_workflows.yml:2759` already emits `::error::UPDATER_PR_VERIFY outcome=rejected reason=<token> stage=<stage>`; example reasons are `release_tag_missing`, `release_clone_failed`, `release_sha_mismatch` and `release_lookup_failed`. The collector's `root_failure_class` comes only from `REVIEW_AUTOFIX_RUN_SUMMARY_V1` and `IMPLEMENT_RUN_RESULT` (`_root_failure_class_from_full_logs` / `_root_failure_class_from_implement_run_result`, lines 2776-2858).
- **Exact fix:** Add a third fallback parser, used only when the first two return `None`. It reads the last `UPDATER_PR_VERIFY outcome=rejected reason=<token>` line and maps it to `updater_verify_<token>`, after extending the `_root_failure_class_from_value` allowlist with these tokens.
- **Expected impact:** Updater verify failures, which are consumer-visible and block wrapper updates, become classifiable from the run row without a log download.
- **Rollback / fail-open:** Collector-only; an unknown token yields `None`.
- Finding check: new — 12-22 R2 (`UPDATE_WORKFLOWS_FETCH`, PR 11696) is applied, but it covers the `update-wrappers` job's template fetch, not the `verify` job. No collector parser for `UPDATER_PR_VERIFY` exists on this ref.

**Fail-open and MCP status (no action):**
- All 40 `SEMBLE_FALLBACK` events in this window are `reason=contract-test` inside CI. `semble_runtime_fallbacks=0`, `semble_fallbacks_excluding_disabled=0` and `semble_bootstraps_failed=0`. This is healthy fail-open behaviour, not a masked broken rollout.
- `SERENA_PROBE` ok, failed and skipped are all 0; Serena is not enabled.

## AI Memory Health

`AI_MEMORY_TELEMETRY` is present in 11 run rows.

| Signal | Value |
|---|---|
| Retrieves | 6 (52188163045, 52183287144, 52133477775, 52122970492, 52179639826, 52112199806) |
| Hit rate (`records_selected > 0`) | 3/6 = 50% |
| Estimated tokens | about 1,447 average on hits (1,380 / 1,380 / 1,580); 195–344 on misses. The budget is not reported in the rows. |
| `keyword_method` | llm 5, plain 1, none 0 |
| `retrieve_duration_ms_max` | 31,596 / 32,205 / 33,688 ms on the three hits; 0 on the three consumer-repo retrieves |
| Push retries (`non_fast_forward`) | 7 (max 6) in 52188163045; 4 (max 2) in 52183287144; 4 (max 4) in 52122970492; 6 (max 3) in 52179639826 |
| `fail_open` / `disabled` / `unavailable` | 0 / 0 / 0 |

- The 0 ms durations are all in consumer repos (fun-token-multi-chain, tele-funtoken-msg-scoring). The likely cause is that consumers run a stable release that predates PR 12207's `duration_ms`: `PROMOTE_CYCLE_STABLE_LAG commits_behind=125` in run 52194279310. This is an inference.
- Push retries are high (up to 6 non-fast-forward retries), but every push converged and `fail_open=0`, so no action is taken here.
- Poller runs (52194373492, 52134299594, 52130580841, 52123142329, 52167248085) show `ops=2` with no retrieve, which is expected.

**M1 — Add `retrieve_select_duration_ms_max` to the collector's `ai_memory` summary**
- **Evidence:** All three timed retrieves took about 32 s, including 52179639826 with `keyword_method=plain`, so LLM keyword extraction does not explain it.
- **Root cause:** `scripts/ai_memory.py:371-372` emits both `duration_ms` (branch read + selection + write) and `select_duration_ms`. `scripts/collect_workflow_logs.py:3345-3349` keeps only the max of `duration_ms`.
- **Exact change:** Add `retrieve_select_duration_ms_max`, with the same bounding as `retrieve_duration_ms_max` (line 820), passed through by `scripts/analyze_workflow_logs.py`.
- **Impact:** Separates memory-branch clone latency from selection latency for a 32 s step that sits on the review and implement critical path.
- **Risk:** None; collector-only.
- Finding check: new — 12-26 M1 (PR 12207) is applied and added the emitter field plus the total max. The select-time max is absent from the collector on this ref.

## GH API Call Audit

No new batching change is justified in this window. Every job ended with a large budget margin and no HTTP 429, secondary rate limit or retry appears in any `log_summary`.

| Run (repo) | Job | Calls | Top call sites | `remaining` |
|---|---|---|---|---|
| 52191905088 (tele-funtoken) | poll | 58 (6 paginated) | process_tracking:41, __run_13:5 | 3,395 |
| 52192831239 (fun-token) | poll | 53 | process_tracking:36, __run_13:5 | 3,602 |
| 52192261887 (binance) | poll | 53 | standalone_stall_recovery:17, unblock_scan:10, standalone_pr_sweeps:9 | 3,615 |
| 52192518940 (bitsafe) | poll | 41 | standalone_stall_recovery:16, unblock_scan:7 | 3,655 |
| 52192067944 (fbc_shutdown) | poll | 42 | standalone_stall_recovery:16, unblock_scan:8 | 3,758 |
| 52193062777 (multi-user) / 52194373492 (mongo) | poll | 20 / 20 | unblock_scan:5 | 3,596 / 3,426 |
| 52191797796 (coding-workflows) | review sweep | 69 (19 paginated; 61 PAT, 8 github_token) | sweep_final_ci:35, sweep_enumerate:18, sweep_ci_cancelled_rerun:8 | 3,857 |
| 52191979972 (coding-workflows) | heal report | 5 | __run_8:5 | 3,814 |

- `process_tracking` is 62–71% of the calls in active-project pollers.
- `standalone_stall_recovery` is about 40% in repos without an active tracking project.
- Both stay far above `POLL_OPTIONAL_PAT_FLOOR=1500` and `POLL_RELEASE_GATE_PAT_RESERVE=1000`.
- The sweep's `sweep_final_ci` is capped by `FINAL_CI_SWEEP_MAX_PER_TICK=10` (`.github/workflows/review_autofix_sweep.yml:1336`).
- No per-item loop violating §14 was identified from the available evidence. Without deep-dive logs, the per-iteration shape inside `process_tracking` can't be verified.

## Prompt Cache & Memory System

- **Claude:** `claude_cache_hit_rate` is 0.905 overall. Implement 0.964, orchestrate_poll 0.946, heal intake 0.952, security audit 0.839, review_autofix 0.850.
- **OpenRouter:** `cache_hit_rate_usage_available` is 0.646, with `cache_hit_rate_coverage` 0.929 (13 of 14 calls report usage; 1 call without usage in tele-funtoken). The summary-level `cache_hit_rate` is `null`.
- **Fragmentation hotspot:** Run 52191705932 (PR #12246 review, 1,551 s). Claude hit rate was 0.706 with 1.76 M cache writes against 4.23 M reads over 12 calls, and the OpenRouter hit rate was 0.565 against 2.0 M reads and 0.52 M writes. This is the only run below 0.79. A likely cause is that this PR was re-reviewed after a base sync, which changes the diff prefix; this is an inference. Layout changes were decided earlier, so none is proposed.
- `CONTEXT_BUDGET_WARN` count is 0 everywhere, so prompt growth is not eroding cache value.
- Memory retrieval effectiveness is covered under AI Memory Health: 50% hit rate, about 1.4 K tokens injected on hits.

## Orchestrator Health

- **Conflict-heal loop:** PR #12246 went `prepush_retry` → `prepush_unverified` → park within 43 minutes (runs 52183287144 and 52188163045). The PR now carries `ai:needs-human` (PR-checks run 52191705649). Track: count of `RESOLVER_TERMINAL prov_reason=prepush_*` per head, plus R1's `prepush_unverified_reasons`.
- **Release lag:** `PROMOTE_CYCLE_STABLE_LAG commits_behind=125 age_h=9`, `PROMOTE_CYCLE_PIN outcome=frozen`, `PROMOTE_CYCLE_PENDING_FIXES count=75` and `PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_age_hours=48` (run 52194279310). Consumers therefore run without recent telemetry; see the 0 ms consumer retrieve durations. Getting the candidate promoted is an operational step, decided earlier.
- **Wedged run:** `AUTOFIX_SWEEP_STALE_QUEUED run_id=47900652161 queued_age_minutes=29073` (sweep 52191797796) was correctly treated as wedged. `AUTOFIX_SWEEP_END dispatched=1 skipped_active=15 skipped_merge_lease_wait=3 failures=0` shows dispatch healthy, and the guard is already on this ref.
- **Untrusted marker:** Tracking issues #12059 and #11898 had their `analysis/workflow-optimization-2026-12-23.md` marker ignored because it came from an untrusted comment author (52194279310). This is working as designed.
- **Closed-PR reviews:** Two fun-token-multi-chain reviews ended `root_failure_class=pr_closed` (52133477775, 52122970492). Run 52133477775 spent 604 s in "Collect PR metadata" before checkout failed. There is a single repo and too few samples to act.

## Pipeline Flow Bottlenecks

1. **CI runner time (queueing plus compute).** 10 sampled CI runs used 342,151 runner-slot-seconds (427 jobs). Runner wait is p50 162 s and p95 4,101 s. `tests-system-python` shards run 1,107–2,248 s, with the slowest shard index varying by run: (11) 2,248 s in 52174383176, (27) 1,869 s in 52188411997, (12) 1,833 s in 52169886859. CI family p95 is 5,456 s. Queue separation and re-sharding were decided earlier, so the actionable item here is S1's hung checkout.
2. **Review/autofix compute.** p50 is 150 s but p95 is 3,094 s. At least 26 internal review runs took over 1,600 s (up to 4,305 s), and none of them has step timing; S2 fixes that.
3. **Poll compute.** tele-funtoken poll ticks take 1,600–2,737 s (15 slow rows), against an `orchestrate_poll` family p50 of 376.5 s. Per-phase attribution waits on S2.
4. **Retry and merge overhead.** The PR #12246 resolver burned two runs (R1). CI re-runs with `retries=1` include 52176131346, 52176759600, 52178685682 and 52175419105.
5. **Clarify → plan → implement fan-out.** Most of these runs are skips (clarify 111/120, plan 98/111, implement 93/109, clarify-respond 108/111). They take 1–11 s each and add queue and API noise rather than latency. The router change was decided earlier.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows (truncated: 1,000 runs listed)
- **Bottlenecks:** CI runner wait (p95 4,101 s) and long shards; review/autofix p95 3,094 s.
- **Failures (6):**
  - PR #12246 resolver provenance ×2.
  - CI `tests/test_security_audit_prompt_policy.py` failure in 52188411997 (PR #12297).
  - `Require every CI job to succeed` in 52176131346.
  - CI quick lint/parity failures in 52163347573 and 52169066565.
- **Cost:** $24.50 Claude (66% of total); 3.57 M OpenRouter tokens.
- **Actions:**
  1. R1, resolver gate reasons. Finding check: new — see R1; the silent branch is at `scripts/review_conflict_resolve.sh:1529-1531`.
  2. S1, checkout step timeout in `tests-main-delta`. Finding check: reopened — 52168288080 shows a 3,598 s checkout, answering the 12-24 "no change proposed" rejection.
  3. S2, jobs for slow successful runs. Finding check: recurring — 12-24 S1 was applied, but no successful slow run carries `slowest_step`.

### shubhodeep1/fun-token-multi-chain
- **Bottlenecks:** runner pickup of 109–112 s in short jobs (52192834665, 52192567416).
- **Failures (9/276):** 7 × Security Dependency Audit `Dependency Audit Gate (solana)` (consumer-owned, decided earlier); 2 × review `pr_closed`.
- **Cost:** $2.41.
- **Action:**
  1. M1, retrieve select-time split; these reviews use memory retrieve. Finding check: new — the collector lacks `select_duration_ms` aggregation.

### shubhodeep1/binance-blessings
- **Failure (1/83):** 52122715234, updater verify.
- **Cost:** $3.51 in poll run 52192261887 (1,236 s).
- **Action:**
  1. R2, `UPDATER_PR_VERIFY` root-failure fallback. Finding check: new — no collector parser exists on this ref.

### shubhodeep1/tele-funtoken-msg-scoring
- **Bottlenecks:** poll ticks of 1,600–2,737 s, and `process_tracking` at 41 of 58 calls.
- **Failures:** 0 of 347.
- **Cost:** $6.89. Reviewer `memory_limit` hit 2 of 4 attempts on `z-ai/glm-5.3-flash` (52112199806).
- **Action:**
  1. S2, which gives poll ticks step timing. Finding check: recurring — 52191905088's `log_summary` reports "no per-step breakdown".

### shubhodeep1/multi-user-ai-agent
- **Failure (1/113):** Finalize Project 26 `Verify Phase 3 parity` (52123236337); consumer-owned, decided earlier. No action passes the check.

### shubhodeep1/mongo-explorer
- 0 failures of 85; poll at 20 calls with `remaining=3426`. No action needed.

### shubhodeep1/bitsafe.io
- 0 failures of 86; `standalone_stall_recovery` at 16 of 41 calls with healthy budget. No action needed.

### shubhodeep1/fbc_shutdown
- 0 failures of 88; poll 171 s, `remaining=3758`. No action needed.

## Metrics Appendix

**Runs**

| Scope | Runs | Success | Failure | Cancelled | Other (skipped etc.) | p50 s | p95 s |
|---|---|---|---|---|---|---|---|
| All | 2,078 | 1,107 | 17 | 33 | 921 | 17 | 1,532 |
| coding-workflows | 1,000 | 358 | 6 | 21 | 615 | 6 | 2,551 |
| fun-token-multi-chain | 276 | 156 | 9 | 0 | 111 | 41.5 | 808 |
| tele-funtoken | 347 | 187 | 0 | 12 | 148 | 13 | 1,689 |
| binance-blessings | 83 | 77 | 1 | 0 | 5 | 587 | 1,161 |
| multi-user-ai-agent | 113 | 92 | 1 | 0 | 20 | 129 | 428 |
| bitsafe.io / fbc_shutdown / mongo-explorer | 86 / 88 / 85 | 79 / 80 / 78 | 0 | 0 | 7 / 8 / 7 | 249 / 140.5 / 153 | 321 / 193 / 300 |

**Tokens, cost and review telemetry**

| Metric | Value |
|---|---|
| Claude calls / turns / cost | 37 / 426 / $37.31 |
| Claude input / output / cache read / cache write | 684 / 256,100 / 34,880,579 / 3,661,598 |
| `claude_cache_hit_rate` | 0.905 |
| OpenRouter calls / prompt / completion / total | 14 / 1,245,607 / 35,842 / 6,603,071 |
| OpenRouter cache read / write | 4,244,904 / 1,076,718 |
| `cache_hit_rate` (summary) / usage-available / coverage | null / 0.646 / 0.929 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 17,000 / 6,015,680 (129 samples) |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Codex tokens | 0 |

**Runner usage (jobs payload sample)**

| Family | n | Slot-seconds | p50 / p95 runner wait (s) |
|---|---|---|---|
| ci | 10 | 342,151 | 162 / 4,101 |
| orchestrate_poll | 13 | 11,155 | 0 / 0 |
| review_autofix | 4 | 4,168 | 77 / 91 |
| security_dependency_audit | 7 | 3,181 | 18 / 542 |

**GH API:** The largest observed job used 69 calls (review sweep 52191797796). The lowest `remaining` was 3,395 (52191905088). No 429s, secondary limits or retries were observed.

**Semble / Serena / other MCP**

| Metric | Value |
|---|---|
| `SEMBLE_QUERY` calls / bytes / sources / static_dup_bytes | 7 / 281,488 (about 40.2 KB per call) / 45 / 0 |
| `SEMBLE_BOOTSTRAP` count / ms total / failed / unused | 7 / 282,000 / 0 / 0 |
| `SEMBLE_FALLBACK` total / contract-test / runtime | 40 / 40 / 0 |
| `SERENA_QUERY` calls / response bytes / tool calls | 0 / 0 / 0 |
| `SERENA_FALLBACK` | 0 |
| Per-target MCP availability (Serena) | probe_ok 0 / probe_failed 0 / probe_skipped 0 |
| Other MCP servers observed | none |

**AI memory:** 6 retrieves; 50% hit rate; `keyword_method` llm 5 / plain 1 / none 0; retrieve duration max 33,688 ms; 21 `non_fast_forward` push retries (max 6); `fail_open` 0.

**Findings check**

| Status | Count |
|---|---|
| new | 3 (R1, R2, M1) |
| recurring | 1 (S2) |
| reopened | 1 (S1) |
| unverified | 0 |
| dropped: already fixed on this ref | 2 (wedged queued-run guard for 47900652161; Semble contract-test fallback exclusion, PR 11910) |
| dropped: previously decided | 9 (fun-token dependency audit gate; Finalize Project 26; CI runner queue / re-sharding; Semble bootstrap/index cache; poller `SEMBLE_AVAILABLE=false` under lazy mode; skipped-run fan-out / comment router; prompt-cache layout and instrumentation; promote-candidate unfreeze; poller per-phase timing line) |

`SINGLE_ISSUE_SECURITY_PASS ... reason=no_clean_ancestor checked=0` appears in 52193381401, 52193162772 and 52193034580. It is not counted as a finding: `checked=0` means the PR had no clean markers yet (`scripts/review_single_issue_security_pass.sh:2724-2735`), which is the expected result on a PR's first audit.

**Data gaps**
- `coding-workflows` is truncated by the page limit.
- The deep-dive logs directory was not mounted, so no `errors/`, `slow/` or `recent/` step logs were read and every log-level claim comes from `log_summary`.
- The success sample rate is 0.07.
- `analysis/recommendation-processing-report.md` was readable and was used for the verdicts above.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 1 of 209 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 1 | 1 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 1 | 1 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 1 | 1 | 0 | 0 | 0 |
