<!-- workflow-log-analysis: window_start=2026-12-15T00:41:54Z window_end=2026-12-16T05:40:10Z run=49727718076 -->
## Executive Summary

- **Data gaps (read first).**
  - Two repositories are **truncated**, so only part of their runs is listed: `shubhodeep1/tele-funtoken-msg-scoring` and `shubhodeep1/coding-workflows` both reached the 1,000-run page cap (`coverage.page_limit_reached=true`). No repository is in `repositories_failed`.
  - The collector lost job data for 12 `coding-workflows` runs. Each `jobs` fetch got HTTP 403 "API rate limit exceeded for user ID 11442166" between 05:43:42 and 05:44:26 UTC. Two of those runs are failures with no failure point: Nightly Validation Self-Test 49700323278 and Workflow Log Analysis 49711122046.
  - Three tele-funtoken log archives returned 404 (49725349600, 49717282282, 49712291229).
  - The run-logs folder `/home/runner/work/_temp/workflow-log-output` does **not exist** in this sandbox. Reliability 1 explains why, and it is a bug. So every deep-dive failure below rests on run rows, `log_summary` and the current code only. `insufficient_data` is false.
- **The Claude-engine analysis pass never receives the run-logs folder, and the report gets no data-gap line for it (Reliability 1).**
  - In `.github/workflows/workflow-log-analysis.yml`, the codex path passes `--include "${RUN_LOGS_DIR}"` (line 1987). The Claude path `claude_run_selected LOG_ANALYSIS …` (lines 2012-2013) never sets `AI_ENGINE_INCLUDE_PATHS`, which is the existing hook in `scripts/ai_engine.sh:152-155, 1114-1119`.
  - `wla_logs_missing` stays `false` on that path, so the data-gap insertion at lines 2061/2115 never fires.
  - Impact: every failure in this window lacks log evidence. That includes 4 review-gate failures, 5 "Run reviewer models" failures, the release-gate Phase 4b failure and 3 CLI install failures. The 2026-11-26 report hit the same missing folder.
  - Fix: a one-line change. Confidence: high.
- **The log collector still burns its retries after GitHub's primary rate limit and still collects `coding-workflows` last (Reliability 2).**
  - 12 failed `jobs` fetches came about 3.5 s apart. That spacing matches 3 attempts with 1 s and 2 s backoffs each, so roughly 36 calls were wasted after the limit was hit (inference).
  - `RETRY_MARKERS` (`scripts/collect_workflow_logs.py:83-93`) still retries `"rate limit"` with no reset-aware wait. `GITHUB_REPOSITORY` is still appended last (`workflow-log-analysis.yml:213`).
  - Impact: the 12 lost failure points, and about 36 PAT calls per incident. Confidence: high on the mechanism, medium on timing.
- **Agent-CLI install steps failed in 3 consumers within about 5 minutes (Reliability 3).**
  - `Install Codex CLI` failed in fun-token-multi-chain clarify 49715653675 (already a re-run, attempt 2) and in tele-funtoken unblock judge 49717396142.
  - `Install OpenCode CLI` failed in binance-blessings review 49716449493.
  - All three ended around 04:23-04:27 UTC (inferred from `created_at` + duration).
  - `.github/actions/install-codex/action.yml:33-39` runs `npm install -g` once with no retry. `install-opencode` already retries npm 3 times after an ECONNRESET incident, but its `opencode models --refresh` (line 57) is unretried and untagged.
  - Impact: about 3 failed AI phases per incident, plus a lost judge round. Confidence: medium.
- **The release gate and review gate failed, and the cause can't be read from the run rows (Reliability 4 and 5).**
  - Test & Mark Stable 49706042783 failed in "Phase 4b: Verify editor restored canary (pytest + retry)" after 6,842 s, 1,841 s of it waiting for a runner. Phase 4b has 9 distinct `status=` outcomes, all written only to `$GITHUB_OUTPUT`, never to a parseable log line.
  - Four `coding-workflows` review gates failed in "Resolve trusted review support commit" within 145 s: 49718620674, 49718637554, 49718951314, 49718958431.
  - Confidence: high that they failed, low on cause.

## Speed Optimizations

1. **(Micro, retry latency) Stop CLI install failures from costing a whole phase re-run. Same change as Reliability 3.**
   - **Evidence:** fun-token-multi-chain `AI Clarify [issue:1141]` 49715653675 failed in `clarify / clarify` › `Install Codex CLI` on run_attempt 2, after 1,193 s. A clarify re-run already costs one full runner queue cycle; the clarify family's p50 runner wait is 537 s.
   - **Root cause:** a single-attempt `npm install -g` in `install-codex`.
   - **Exact change:** see Reliability 3.
   - **Estimated savings:** one queue cycle plus the step time per transient npm failure, about 9-20 minutes per affected phase.
   - **Risk:** low. The retry adds at most 30 s of backoff.
   - Finding check: new — same finding as Reliability 3 (counted once); no entry for `install-codex` / npm retry in `analysis/recommendation-processing-report.md`.

No other speed recommendation passed the check:
- **Runner-queue saturation** is the dominant latency. Runner wait p50 is 3,534 s for `ci` and 1,841 s for `test_and_mark_stable`. Consumer control-plane jobs wait 3-7 minutes for 3-10 s of work (49726546179, 49726138277, 49726604341). CI uses 124,727 of the 175,758 sampled slot-seconds (71%).
- `max-parallel: ${{ fromJSON(vars.CI_SYSTEM_PYTHON_MAX_PARALLEL || '16') }}` is already on the ref (`ci.yml:2785`).
- CI re-sharding was previously decided (report lines 2004, 2339).

## Cost Optimizations

No new cost recommendation passed the findings check. Observed values:

- **Claude.** One fun-token-multi-chain review (49469734209, PR #1135) carried all Claude spend: 4 calls, 35 turns, $6.164153, `claude_cache_hit_rate` 0.875664 (4,047,504 cache-read tokens vs 574,650 written).
  - Its OpenRouter side: 4 calls, 2,818,384 total tokens, 2,305,893 cache-read.
  - It is a single sample, so no model or reasoning change is justified.
- **OpenRouter in the release gate.** Test & Mark Stable 49706042783 made 14 calls with `cache_hit_rate` 0.0: 28,047 cache-write tokens of 30,213 prompt tokens, with no reads. That is about 2.2k-token prompts that never reuse their cache. The absolute cost is under 34k tokens, so it is not material.
- **Semble.** 3 queries, 116,872 bytes (about 39 KB per query), 14 sources, `static_dup_bytes_total` 0, 0 runtime fallbacks.
  - Semble adds context without duplicating static context.
  - Bootstrap cost is 41,493 ms over 3 bootstraps (about 13.8 s each; 0 failed, 0 unused).
  - The poller's `SEMBLE_AVAILABLE=false` under lazy mode was previously decided (report line 2403).
- **Serena** logged no calls.
- **Avoidable reruns:** see Reliability 3 (clarify 49715653675 was already attempt 2).

## Reliability Improvements

1. **Pass the staged run-logs folder to the Claude-engine LOG_ANALYSIS pass, and log whether it was passed.**
   - **Failure evidence:**
     - The prompt says the run-logs folder is "Mounted read-only in the sandbox at this path", but it does not exist in this Claude-engine sandbox.
     - Deep-dive failure rows have `log_download_status: success`, so their logs were collected and then not shown to the analyst. Examples: 49706042783, 49718620674, 49715653675, 49716449493.
     - `_normalized_run_view` (`scripts/analyze_workflow_logs.py:234-298`) carries no log text, and `log_summary` only covers runs that were not selected for deep-dive. So the deep-dive failures, the most important runs, arrive with neither excerpt nor summary.
   - **Root cause category:** wiring bug, one engine path missing an argument.
     - `.github/workflows/workflow-log-analysis.yml:1987` (codex) passes `${wla_run_logs_include_args[@]}`.
     - Lines 2012-2013 (Claude) don't.
     - `scripts/ai_engine.sh:1114-1119` already turns `AI_ENGINE_INCLUDE_PATHS` into `--include` for the same isolation helper. `implement.yml:5195` uses it the same way.
   - **Exact fix** (one line plus one log line):
     ```bash
     AI_ENGINE_MODEL_HINT="${WORKFLOW_EDITOR_MODEL}" AI_ENGINE_EFFORT_HINT="" AI_ENGINE_INCLUDE_PATHS="${RUN_LOGS_DIR}" \
       claude_run_selected LOG_ANALYSIS "${CODEX_PROMPT_FILE}" "${REPORT_FILE}" "${PWD}" -- wla_codex_analyze
     ```
     - After staging succeeds (after line 1904), emit `WORKFLOW_LOG_ANALYSIS_COVERAGE logs=staged mode=${wla_run_logs_mode}`. Today only `logs=missing` is logged.
     - Extend the workflow contract test that pins line 1987's `--include` so it also pins the Claude call's `AI_ENGINE_INCLUDE_PATHS`.
     - Check `wc -c` against §24's 480,000-byte guard.
   - **Expected impact:**
     - Every future Claude-engine report gets the untruncated deep-dive logs. That covers the 13 unattributed failures in this window (Reliability 4/5, Reliability 3, and the 5 `review / codex-agent` › `Run reviewer models` failures: 49473118957, 49489679173, 49482517850, 49674719362, 49641422827).
     - Failure-cause confidence moves from low to high.
   - **Rollback / fail-open:** an empty `RUN_LOGS_DIR` (missing artifact) yields an empty include list, which `ai_engine.sh` skips. The mount is the same bounded (≤200 MiB) read-only copy the codex path already gets, so there is no new trust boundary. Rollback is removing the variable.
   - Finding check: new — no verdict on the Claude-path include in `analysis/recommendation-processing-report.md` (the 2026-11-26 report that also lacked the folder has no processing entry); cause present at `workflow-log-analysis.yml:2012-2013`.

2. **Make the collector wait for the primary rate-limit reset once, then stop, and collect the home repository first.**
   - **Failure evidence:**
     - `errors[]` has 12 `scope: jobs` HTTP 403 "API rate limit exceeded for user ID 11442166" for `shubhodeep1/coding-workflows`, 05:43:42 to 05:44:26 UTC.
     - The affected runs include 49700323278 (Nightly Validation Self-Test, failure, 7,932 s), 49711122046 (Workflow Log Analysis, failure), 49702541727 (CI [pr:11343] [delta], cancelled, 8,173 s), 49714885403 and 49701753852. All show `jobs_fetch_status: failure` and `failure_point: null`.
     - The shared PAT still had `remaining=3482` at about 05:32 in sweep 49726998850. It ran out within about 12 minutes, and the collector was active (inference).
   - **Root cause category:** retry policy plus ordering.
     - `gh_api_json` / `gh_api_bytes` (`scripts/collect_workflow_logs.py:770-778, 816-825`) treat `"rate limit"` like a transient error and retry 3 times with 1 s/2 s sleeps. A primary limit lasts until the reset.
     - `jobs` failures are caught per run (lines 3236-3246), so each later run repeats the 3 doomed calls.
     - `resolve_repos` appends `${GITHUB_REPOSITORY}` after all consumers (`workflow-log-analysis.yml:213`), so the home repository is always the one starved.
   - **Exact fix:**
     - (a) When stderr contains `api rate limit exceeded` (primary, not `secondary`), make one `gh api rate_limit` call; that endpoint does not count against `core`.
       - If `reset - now ≤ COLLECT_RATE_LIMIT_MAX_WAIT_SECS` (new, default `120`, check the name is unused), sleep once and retry once.
       - Otherwise set a process-wide `core_exhausted` flag.
     - (b) While the flag is set, skip remaining `jobs` and `logs` fetches with `jobs_fetch_status="skipped_rate_limited"` and a single `errors[]` entry. No per-run calls.
     - (c) In `resolve_repos`, put `GITHUB_REPOSITORY` first. The dedupe loop (lines 216-224) keeps the first copy.
     - (d) Print `COLLECT_RATE_LIMIT outcome=waited|exhausted wait_s=<n> skipped_runs=<n>` so the gap is countable.
   - **Expected impact:** in this window the 12 fetches would have been recovered (a wait of ≤120 s, if the reset fell inside it) or skipped after 1 call instead of about 36. The pipeline's own repository is never the one truncated by budget.
   - **Rollback / fail-open:** `COLLECT_RATE_LIMIT_MAX_WAIT_SECS=0` turns off the wait. The skip path still produces a report, as today.
   - Finding check: new — the 2026-11-26 report raised this (its Reliability 1/2) but has no entry in `analysis/recommendation-processing-report.md`; cause still present at `collect_workflow_logs.py:83-93, 770-778` and `workflow-log-analysis.yml:213`.

3. **Add a bounded retry to `install-codex` and a stage-tagged outcome line to both install actions.**
   - **Failure evidence:**
     - fun-token-multi-chain `AI Clarify [issue:1141]` 49715653675: `Install Codex CLI`, run_attempt 2, 1,193 s.
     - tele-funtoken-msg-scoring `Unblock judge #6291` 49717396142: `judge / unblock-judge` › `Install Codex CLI`, 182 s.
     - binance-blessings `AI Review` 49716449493: `review / codex-agent` › `Install OpenCode CLI`, 685 s.
     - All three ended within about 04:23-04:27 UTC (inferred from `created_at` + duration), across 3 repositories. That fits a transient registry or network fault (inference).
   - **Root cause category:** transient-network fragility.
     - `.github/actions/install-codex/action.yml:33-36` runs `npm install -g` once.
     - `install-opencode/action.yml:40-49` already retries npm, but `opencode models --refresh` (line 57; a models.dev fetch) fails on its first error, and none of the three failure stages logs which one failed.
   - **Exact fix:**
     - In `install-codex`, add input `install_max_attempts` (default `"3"`, the same contract as `install-opencode`). Wrap the `npm install -g …` in the same `until … sleep $((attempt*10))` loop. Emit `INSTALL_CLI tool=codex stage=npm outcome=ok|fail attempts=<n>`.
     - In `install-opencode`, emit `INSTALL_CLI tool=opencode stage=npm|version|models_refresh outcome=fail attempts=<n>` before each `exit`/failure.
     - Bump the pinned SHAs in the 11 calling workflows (`clarify.yml`, `unblock_judge.yml`, `review_autofix.yml:2460`, and the others pinning `install-codex@cbe65b01…`) in the same PR.
   - **Expected impact:** about 3 failed AI phases per transient npm incident become a ≤30 s delay. The heal intake can tell an infrastructure blip from a code defect, as the `install-opencode` comment intended for #37862635273.
   - **Rollback / fail-open:** `install_max_attempts: 1` restores today's behaviour. Global npm install is idempotent, and the version check (`codex --version`) still fails closed.
   - Finding check: new — no entry for `install-codex` / `install-opencode` / npm retry in `analysis/recommendation-processing-report.md`; cause present at `install-codex/action.yml:33-39`.

4. **Emit one parseable outcome line for the release gate's Phase 4b.**
   - **Failure evidence:**
     - Test & Mark Stable 49706042783 failed at `e2e-smoke-test` › "Phase 4b: Verify editor restored canary (pytest + retry)". Duration 6,842 s, runner wait 1,841 s (`runner_wait_by_family.test_and_mark_stable`).
     - `stable` has not been released since 2026-12-07 (`analysis/issue-pr-audit-2026-12-10.md`), and this window adds one more red gate.
   - **Root cause category:** missing diagnostic.
     - `scripts/stable_e2e_step_verify_bait_removed.sh` has 9 distinct outcomes, written only as `status=…` into `$GITHUB_OUTPUT` (lines 52, 285, 293, 298, 302, 328-523): `pytest_unavailable`, `fetch_failed`, `pr_head_fetch_failed`, `no_editor_commit`, `retry_dispatch_failed`, `retry_queued_timeout`, `retry_timeout` and others.
     - So a queue-saturation timeout (`retry_queued_timeout`) and a real editor regression (`no_editor_commit`) look the same in run rows and heal fingerprints.
   - **Exact fix:**
     - Add a helper in that script, `_phase4b_status() { echo "status=$1" >> "$GITHUB_OUTPUT"; echo "STABLE_E2E_PHASE4B outcome=$1 pr=${PR_NUMBER:-none} retry_run=${RETRY_RUN_ID:-none}"; }`, and route every `status=` write through it.
     - Add the prefix to the stable log-prefix registry through an `agents.d/` fragment (§25), and add a `changelog.d/` fragment.
   - **Expected impact:** each red gate is classed as infrastructure (queued/timeout) or pipeline regression without reading logs. That decides whether the heal or a re-run is the right response.
   - **Rollback / fail-open:** log-only; outputs are unchanged.
   - Finding check: new — `canary-preflight` was **deferred** as broader follow-up (report line 724, not a decision against it); `empty-editor-shortcut-and-phase4b-gating` (line 183) is a different change; no `STABLE_E2E_PHASE4B` line exists on this ref.

5. **The `Resolve trusted review support commit` failures recur. Read their existing cause lines once Reliability 1 lands.**
   - **Failure evidence:** four `Internal: AI Review & Autofix` runs in `coding-workflows` failed at `review / gate` › "Resolve trusted review support commit" within 145 s: 49718620674 (04:29:20), 49718637554 (04:29:28), 49718951314 (04:31:42), 49718958431 (04:31:45). They fell inside the promote cycle: Test & Mark Stable 49706042783 ran about 02:58-04:52, and other runs show `SCRIPT_REF 07138a82` from promote-candidate (inference on correlation).
   - **Root cause category:** unknown. Candidates in the code are `gh_api_retry` giving up on `branches/main` / `branches/promote-candidate` (`review_autofix.yml:523, 557`), or the bootstrap fallback to plain `gh api` when `GH_API_RETRY bootstrap unavailable` (line 454).
   - **Exact next step:** no new code. The step already logs `GH_API_RETRY outcome=gave_up|permanent kind= status= endpoint=` and `::error::Review support …`. After Reliability 1, the next analysis reads those lines for these 4 run IDs. If `kind=rate_limit`, it joins Reliability 2's shared-PAT exhaustion pattern.
   - **Expected impact:** the four failures get a real cause.
   - **Rollback:** not applicable.
   - Finding check: recurring — prior verdicts `already-implemented` at report lines 1915, 2319 and 2396 (retry + cause lines); this window still shows 4 failures in 145 s.

Healthy signals: `BREAK_GLASS` 0, `CONTEXT_BUDGET_WARN` 0. All 40 `SEMBLE_FALLBACK` lines are `contract-test` (CI 32, Test & Mark Stable 4, Nightly 4), with 0 runtime fallbacks, so this is healthy test coverage, not a masked rollout. No `SERENA_FALLBACK` or `SERENA_PROBE` lines.

## AI Memory Health

- **`retrieve`:** 1 operation, in fun-token-multi-chain review 49469734209.
  - Hit rate 0% (`retrieve_hits` 0).
  - `retrieve_tokens_sum` 284, so the average `estimated_tokens` is 284. The budget value was not carried in the run row.
  - `keyword_method`: `llm` 1, `plain` 0, `none` 0.
- **Other operations:** that run logged 6 ops in total. The orchestrate pollers each logged 2 ops and 0 retrieves (mongo-explorer 49727634253, multi-user-ai-agent 49727317654, bitsafe.io 49727236925). binance-blessings review 49716449493 (failed at install) logged 1 op.
- **Flags:** `fail_open` 0, `disabled` 0, `unavailable` 0, `retrieve_unavailable` 0, `push_retries_max` 0.
- **Assessment:** emission works. One zero-record retrieve is too small a sample to call a retrieval-quality problem, so no recommendation is made. Re-check once Reliability 1 gives the analyst full logs, where every `AI_MEMORY_TELEMETRY` line is visible.

## GH API Call Audit

| Workflow / job / step | Evidence | Pattern |
|---|---|---|
| Workflow Log Analysis collector (`collect_workflow_logs.py`) | 12× `jobs` 403 at about 3.5 s spacing, 05:43:42-05:44:26 | Per-run retries after primary-limit exhaustion: about 36 wasted calls (inference) |
| Internal: AI Review Autofix Sweep 49726998850 | `GH_PAT_BUDGET … used_in_job=98 calls_in_job=147 paginated_in_job=34`, `GH_PAT_STEP_CALLS … __run_6:116` | One step makes 79% of the calls, and nothing was dispatched (`AUTOFIX_SWEEP_END dispatched=0 candidates=29`) |
| fun-token-multi-chain AI Review 49725443906 | `calls_in_job=20 used_in_job=60`, `GH_PR_READ_CACHE hits=1 misses=3` | Low volume |
| cancel_on_pr_close: coding-workflows 49726610553 / fun-token 49726634479 | `file_list_fetches=2 file_list_cache_hits=0`, `elapsed_ms=28052` / `13845` | Per-base lease ticks, sequential |
| tele-funtoken auto-heal reconcile 49725642915 | `processed=20 skipped_budget=20` at about 0.2 s/item | About 20 calls, no 429 |

1. **G1: stop the collector's per-run retries after primary-limit exhaustion, and wait for the reset once.** This is the same change as Reliability 2.
   - It removes about 3 calls per remaining failed or cancelled run once `core` is exhausted, about 36 calls in this window.
   - It also stops the collector draining the shared PAT that the pollers, sweeps and review gates use (§14).
   - Finding check: new — same finding as Reliability 2 (counted once).

Not raised again:
- The sweep `__run_6` hotspot (review-sweep batching kept; report line 1703).
- Merge-train file-list and per-base tick rows (rejected at line 2144).

## Prompt Cache & Memory System

- **`cache_hit_rate`:** 0.808714 overall (`cache_hit_rate_coverage` 1.0, usage available 0.808714). `claude_cache_hit_rate` is 0.875664. The fun-token-multi-chain review stack reached 0.825583.
- **The one cache miss pattern:** Test & Mark Stable 49706042783 recorded 14 OpenRouter calls with 0 cache reads and 28,047 cache writes. Short prompts that are written every call but never reused fragment the cache. The total is about 30k prompt tokens, so this is not material and no change is proposed.
- `CONTEXT_BUDGET_WARN` is 0, so prompt growth is not eroding cache value.
- **Memory retrieval:** see AI Memory Health (n=1, 0 hits).
- **Fail-open:** no `fail_open` entries and no Semble runtime fallbacks.
- No recommendation passed the findings check. Prompt-cache logging was previously decided (report line 2339).

## Orchestrator Health

Signals in this window (log summaries):
- **Merge lease, tele-funtoken (49726306695).** `MERGE_LEASE pr=6731 base=main … holders=1 hold_s=6191 waiters=1`. Waiter #6738 is blocked by `holder_shares_paths`, and `MERGE_LEASE_HOLDER_REDISPATCH … reason=runs_active`. This is a long but legitimate hold.
- **Merge train, fun-token-multi-chain (49726634479).** `MERGE_TRAIN_GATE pr=1145 … conflict=conflict action=block`, `MERGE_TRAIN_STILL_QUEUED pr=1145 blockers=#1144`, `oldest_queued_age_secs=809`.
- **Review sweep, coding-workflows (49726998850).**
  - 19 of 29 candidates were `skipped_merge_lease_wait` and 2 were `skipped_round_cap`.
  - `REVIEW_SWEEP_ROUND_CAP … pr=#11139 rounds=10 max=10` (escalated), with #11091 at 11/10.
  - #11297 `approved_head_final_ci_failed` after `repair_finished used=1 max=2`.
- **Unblock judge.** #10988 is holding on `pr_on_branch ref=10994@main` (49726924160). Judge #6291 (tele) lost its round to `Install Codex CLI` (49717396142); see Reliability 3.
- **Unlinked runs.** `coding-workflows` scheduled cleanup (49726610553) keeps 3 unlinked `pull_request` runs that have been queued since 2026-08-19 and 2026-09-13 (32215723558, 34748435167, 34748435180). They are listed each tick, as already implemented (report line 2318).
- **Auto-heal reconcile, tele (49725642915).** `listed=40 processed=20 skipped_budget=20`, and 19 of the 20 processed are `reason=human_review`. The code is consumer-owned (not in this repository).

**Recommendations:** the only one touching orchestrator health is Reliability 3, which removes the lost judge round. It is counted there.

**Indicators to track:**
- `MERGE_LEASE … hold_s` p95 per base.
- `AUTOFIX_SWEEP_END skipped_merge_lease_wait / candidates`.
- `REVIEW_SWEEP_ROUND_CAP outcome=already_escalated` count.
- `UNBLOCK_JUDGE … outcome=holding` age.
- After Reliability 3: `INSTALL_CLI outcome=fail` per day.

## Pipeline Flow Bottlenecks

| Stage | Queueing (runner wait p50 / p95) | Compute / wall | Retry | Merge / conflict |
|---|---|---|---|---|
| clarify | 537 s / 537 s | p95 340 s | 49715653675 failed again on attempt 2 (install) | — |
| plan / implement | implement 2 s / 430 s | implement p95 1,287 s; 49669679994 failed in `Run Codex implementation` | — | — |
| review/autofix | 59 s / 2,619 s | p95 2,582 s; 5× `Run reviewer models` failures, 2× `Evaluate review gate` (fun-token 49469592379, 49465477699), 4× support-commit | 49473118957 failed again on attempt 2 | 19/29 sweep candidates in lease wait |
| CI | 3,534 s / 4,788 s | p50 422 s, p95 8,194 s; shard 11 (49690146613) and 22 (49664558122) failures | — | — |
| release gate | 1,841 s | 6,842 s, Phase 4b failure | — | — |
| poll / cancel / alert | cancel 95 s / 475 s; summaries show 3-7 min waits for 3-10 s of work | — | — | tele #6731 lease held for 6,191 s |

Queueing is the largest overhead, then compute in CI and the release gate, then retry. The levers that passed the check, ordered by end-to-end impact:

1. **Reliability 1 (logs for the analyst).** It unlocks diagnosis of the 13 unattributed failures across review, CI and the release gate.
   - Finding check: new — same as Reliability 1 (counted once).
2. **Reliability 4 (Phase 4b outcome).** It separates queue timeouts from editor regressions on the release-critical path.
   - Finding check: new — same as Reliability 4 (counted once).
3. **Reliability 3 (install retry).** It stops transient npm faults from turning into whole-phase re-runs.
   - Finding check: new — same as Reliability 3 (counted once).
4. **Reliability 2 (collector budget).** It protects the shared PAT that review gates and pollers depend on.
   - Finding check: new — same as Reliability 2 (counted once).

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Bottlenecks:**
  - CI runner wait p50 is 3,534 s.
  - The slowest CI runs took 9,687 s (49687488186), 9,558 s (49702437662, [pr:10991] [delta]) and 8,992 s (49701142608).
  - Release-gate runner wait was 1,841 s.
  - Truncated at 1,000 runs.
- **Failure modes:**
  - 13 failures: 4 support-commit gate failures, Phase 4b (49706042783), CI shards 11 and 22, implement 49669679994, nightly 49700323278, Workflow Log Analysis 49711122046 (both without a failure point), and Copilot ×2.
  - 12 jobs-fetch rate-limit losses.
- **Cost:** 14 OpenRouter calls in the release gate (33,866 tokens, 0% cache read). Semble: 2 queries, 84,008 bytes.
- **Actions:**
  1. Reliability 1. Finding check: new — Claude path at `workflow-log-analysis.yml:2012-2013` lacks `AI_ENGINE_INCLUDE_PATHS`.
  2. Reliability 2. Finding check: new — `collect_workflow_logs.py:83-93` and `workflow-log-analysis.yml:213` unchanged; 2026-11-26 report unprocessed.
  3. Reliability 4. Finding check: new — no `STABLE_E2E_PHASE4B` line; `canary-preflight` only deferred (report line 724).

### shubhodeep1/fun-token-multi-chain
- **Bottlenecks:** Security Dependency Audit p50 1,559 s; review runs up to 4,407 s.
- **Failure modes:** 9 failures.
  - 3× `Run reviewer models` (49473118957, 49489679173, 49482517850).
  - 2× `Evaluate review gate`.
  - 3× frontend dependency audit gate, which is consumer state (previously decided, report line 2335).
  - 1× `Install Codex CLI` (49715653675).
- **Cost:** all Claude spend, $6.16 (49469734209).
- **Actions:**
  1. Reliability 3. Finding check: new — single-attempt npm in `install-codex/action.yml:33-36`.
  2. Reliability 1, so the 5 review failures get a cause. Finding check: new — same as Reliability 1.

### shubhodeep1/tele-funtoken-msg-scoring
- **Bottlenecks:** p95 937 s; poller runs up to 2,191 s; truncated at 1,000 runs; 3 log archives missing (404).
- **Failure modes:** 5 failures.
  - 2× `Run reviewer models` (49674719362, 49641422827).
  - `Install dependencies` in implement 49707548729 (consumer app).
  - `Install Codex CLI` in unblock judge 49717396142.
  - Copilot `Processing Request (Linux)` 49717001196 (GitHub-owned; previously decided, line 550).
- **Cost:** none recorded.
- **Actions:**
  1. Reliability 3. Finding check: new — same as Reliability 3.
  2. Reliability 1. Finding check: new — same as Reliability 1.

### shubhodeep1/binance-blessings
- **Bottlenecks:** p95 908 s.
- **Failure modes:** 1 failure, `Install OpenCode CLI` in AI Review 49716449493 (685 s).
- **Cost:** none recorded.
- **Actions:**
  1. Reliability 3: a stage tag for `opencode models --refresh`. Finding check: new — `install-opencode/action.yml:57` is unretried and untagged.

### shubhodeep1/mongo-explorer
- **Bottlenecks:** cancel-on-close waited about 7 min for 10 s of work (49726604341).
- **Failure modes:** 42 zero-second `tier1-*` failures, 7 per family across 6 families, 2026-12-15 04:33-05:03 UTC.
- **Cost:** none recorded.
- **Actions:** none passed the check. The tier1 workflows are consumer files; the "R3, consumer mongo-explorer part" verdict was rejected as outside this repository (report line 2308).

### shubhodeep1/multi-user-ai-agent
- **Bottlenecks:** the poller waited 4m09s of 505 s (49727317654).
- **Failure modes:** 0 failures in 174 runs.
- **Actions:** none needed.

### shubhodeep1/bitsafe.io
- **Bottlenecks:** the poller waited 4m13s of 490 s (49727236925).
- **Failure modes:** 0 failures in 174 runs.
- **Actions:** none needed.

### shubhodeep1/fbc_shutdown
- **Bottlenecks:** the poller waited 5m09s of 485 s (49727062639).
- **Failure modes:** 0 failures in 175 runs.
- **Actions:** none needed.

## Metrics Appendix

**Run counts and rates**

| Repo | Runs | Success | Failure | Cancelled | Other | Fail rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| coding-workflows (truncated) | 1,000 | 413 | 13 | 24 | 550 | 1.3% | 9 | 1,736 |
| tele-funtoken-msg-scoring (truncated) | 1,000 | 439 | 5 | 10 | 546 | 0.5% | 9 | 937 |
| fun-token-multi-chain | 910 | 510 | 9 | 10 | 381 | 1.0% | 90 | 1,256 |
| binance-blessings | 391 | 226 | 1 | 5 | 159 | 0.3% | 57 | 908 |
| mongo-explorer | 252 | 181 | 42 | 9 | 20 | 16.7% | 118 | 545 |
| fbc_shutdown | 175 | 172 | 0 | 3 | 0 | 0% | 125 | 538 |
| bitsafe.io | 174 | 172 | 0 | 2 | 0 | 0% | 190 | 761 |
| multi-user-ai-agent | 174 | 171 | 0 | 3 | 0 | 0% | 188 | 807 |
| **Total** | **4,076** | **2,284** | **70** | **66** | **1,656** | **1.7%** | **36** | **1,113** |

**Runner wait and slots (sampled)**

| Family | Wait p50 / p95 s | Jobs | Slot-s |
|---|---|---|---|
| ci | 3,534 / 4,788 | 167 (n=4) | 124,727 |
| test_and_mark_stable | 1,841 / 1,841 | 15 | 19,978 |
| orchestrate_poll | 0 / 0 | 63 | 12,546 |
| review_autofix | 59 / 2,619 | 158 | 9,188 |
| cancel_on_pr_close | 95 / 475 | 19 | 5,716 |
| clarify | 537 / 537 | 4 | 655 |

**Cost and telemetry**

| Metric | Value |
|---|---|
| OpenRouter calls / prompt / completion / total tokens | 18 / 273,530 / 28,990 / 2,852,250 |
| OpenRouter cache read / write | 2,305,893 / 271,884 |
| Claude calls / turns / output tokens / cost | 4 / 35 / 37,861 / $6.164153 |
| Claude cache read / write | 4,047,504 / 574,650 |
| codex calls | 0 |
| `cache_hit_rate` / `claude_cache_hit_rate` | 0.808714 / 0.875664 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (n=128) | 72,000 / 9,405,180 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |

**GH API**

| Source | Value |
|---|---|
| Collector `errors[]` | 12 jobs-scope 403 (primary limit, coding-workflows), 3 logs-scope 404 (tele) |
| Sweep 49726998850 | calls 147, used 98, remaining 3,482, `__run_6` 116 |
| Review 49725443906 | calls 20, used 60, remaining 3,570, PR-read cache 1 hit / 3 misses |

**MCP**

| Server | Queries | Bytes | Sources / static dup | Bootstrap ms (n) | Fallbacks (runtime / contract-test) | probe_ok / probe_failed / probe_skipped |
|---|---|---|---|---|---|---|
| Semble | 3 (fun-token 1 = 32,864 B; coding-workflows 2 = 84,008 B) | 116,872 | 14 / 0 | 41,493 (3; 0 failed, 0 unused) | 0 / 40 | n/a / n/a / n/a |
| Serena | 0 (0 tool calls, 0 response bytes) | 0 | — | — | 0 / 0 | 0 / 0 / 0 |

Other MCP servers observed: none.

**Reviewer findings:** 1 run, PR #1135.

| Reviewer | Raised | Lone | Lone accepted | Shared |
|---|---|---|---|---|
| anthropic/claude-opus-5.5 | 4 | 2 | 2 | 2 |
| z-ai/glm-5.3-flash | 2 | 0 | 0 | 2 |
| openai/gpt-6-luna | 1 | 0 | 0 | 1 |

**Findings check**

| Status | Count |
|---|---|
| new | 4 (Reliability 1-4; cross-section restatements counted once) |
| recurring | 1 (Reliability 5) |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 2 (CI `max-parallel`, `ci.yml:2785`; check-failure-triage `branches-ignore` trigger filter, `ai-check-failure-triage.yml:24-27`) |
| dropped: previously decided | 9 (mongo-explorer tier1, line 2308; fun-token dependency audit, lines 2335/2403; CI re-shard / first-failing-test, lines 2004/2339; Copilot reviewer, line 550; poller Semble lazy, line 2403; comment-router / skipped-run fan-out, lines 2390/1742/1859; sweep hotspot, line 1703; merge-train rows, line 2144; consumer auto-heal reconcile cap, by the outside-this-repository precedent of lines 2308/2335) |

**Data gaps and next collection steps**

- **Run-logs folder** missing in the Claude sandbox; Reliability 1 is the fix.
- **Truncation:** two repositories hit the 1,000-run page cap (coding-workflows, tele-funtoken-msg-scoring).
- **Lost failure points:** 12 runs, from the collector rate limit.
- **Missing archives:** 3 tele log archives (404).
- **Cost telemetry** for Claude comes from one review run.
- **Success sampling:** 1 sampled success run (`success_sample_rate` 0.07).
- **Next steps:**
  - Once Reliability 1 lands, grep runs 49718620674, 49718637554, 49718951314 and 49718958431 for `GH_API_RETRY outcome=` and `::error::Review support`.
  - Grep 49706042783 for the Phase 4b `::error::` line.
  - Grep 49715653675, 49717396142 and 49716449493 for the npm error text.
- **Processing report:** `analysis/recommendation-processing-report.md` was readable. `analysis/workflow-optimization-2026-11-26.md` has no processing entry.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 1 of 464 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 1 | 4 | 2 | 0 | 2 |
| `openai/gpt-6-luna` | 1 | 1 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 1 | 2 | 0 | 0 | 0 |
