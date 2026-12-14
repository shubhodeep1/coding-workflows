<!-- workflow-log-analysis: window_start=2026-12-06T13:12:21Z window_end=2026-12-08T03:47:49Z run=47976359698 -->
## Executive Summary

- **Data gaps (read first).** Four repositories are truncated: shubhodeep1/tele-funtoken-msg-scoring, shubhodeep1/fun-token-multi-chain, shubhodeep1/binance-blessings and shubhodeep1/coding-workflows. Each hit the 1,000-run page limit, so only part of their runs are listed. No repository failed. The run-logs directory (`/home/runner/work/_temp/workflow-log-output`) does not exist in this sandbox, so no deep-dive log was readable. All findings come from `analysis_context.json` run rows and the current repository code. Confidence: high.
- **Reliability 1: log selection spends failure slots on zero-second runs.** 90 of 147 failures (61%) are 0-second `tier1-*` runs in fbc_shutdown and mongo-explorer. The collector ranks failures only by recency, so 8 of the roughly 15 failure log slots went to fbc_shutdown Tier 1 runs whose archives return 404 (47979879649 … 47971857447). Meanwhile, none of the 7 review_autofix failures (635–4,700 s) and none of the 32 fun-token gate failures got a log. Moving 0-second failures to the end of the queue would roughly double the useful failure deep-dives per window and save 8–12 404 calls. Confidence: high.
- **Reliability 2: review failures are not classified.** Five runs failed at `review / codex-agent` › `Run reviewer models` (47955927440, 47943544982, 47971671203, 47770401758, 47878333402). The reviewer already logs `REVIEWER_ATTEMPT_RESULT … failure_class=`, but the collector never parses that line. Parsing it into run rows would expose the failure class (timeout, stall or provider error). Confidence: medium.
- **Reliability 3 / AI Memory: collected telemetry is dropped before analysis.** `_normalized_run_view` (`scripts/analyze_workflow_logs.py:228-264`) does not copy `ai_memory` or `resolver_terminal`. The collector does collect both (`collect_workflow_logs.py:2433`, `:2271`). As a result, AI Memory Health and the resolver exit classes are blank in every report, including this one. Confidence: high.
- **Reliability 4: two failures point at a step that succeeded.** Two failed runs name a terminal step whose conclusion is `success`: 47915863700 (AI Review [pr:6139], 3,305 s) and 47957428631 (Solana OFT CI, 2,812 s). The step that actually ended the job is never identified. Recording the first unfinished step and the time gap, from the jobs payload the collector already fetches, would close this gap. Confidence: medium.

## Speed Optimizations

No speed recommendation passes the findings check this window.

- The biggest latency is runner queueing. `runner_wait_by_family` shows p50 / p95 waits of:
  - security_dependency_audit: 1,475 / 3,923 s
  - npm_audit_gate: 1,704 / 1,790 s
  - security_codeql: 2,277 s
  - ci: 234 / 7,773 s
- Most of that queueing comes from consumer workflows. For example, fun-token-multi-chain ran 17 Security Dependency Audit and 15 Solana OFT CI failures between 2026-12-07T17:08Z and 2026-12-08T02:06Z. Fixing the fun-token dependency audit was rejected as outside this repository (processing report line 2333), and runner queue-time separation was rejected as measurement-only (lines 2285, 2337). Both are counted as dropped.
- The Semble index cache speedup was rejected as unsafe deserialization (lines 2297, 2327) and is also dropped.
- Critical-path note (an inference): coding-workflows `CI [pr:10870] [delta]` 47949584906 ran 13,645 s, and `CI [pr:10807] [delta]` 47949548505 was cancelled at 12,465 s with `final-ci-failed` cancelled before its first step. With CI runner wait at p95 7,773 s, queueing rather than test compute likely dominates. Without logs this cannot be confirmed.

## Cost Optimizations

No cost recommendation passes the findings check. Assessment:

- **Spend.** Claude: $31.62 across 28 calls. That is 26 review_autofix calls ($30.47) and 2 implement calls ($1.15). Claude tokens: 446 input, 240,164 output, 28,284,299 cache read, 3,345,999 cache write. OpenRouter: 8 calls, 2,470,416 prompt tokens, 58,108 completion tokens, 13,435,648 cache-read tokens.
- **Largest runs.** All are on tele-funtoken-msg-scoring:
  - AI Review 47969723645: $13.39 (8 Claude calls, 1,281,434 cache-write tokens, 4,791 s).
  - 47957637815: $6.98.
  - 47965314392: $6.66 (10 calls, 131,024 output tokens).
- **Cache.** The fleet `cache_hit_rate` of 0.845 covers OpenRouter only (`compute_cache_hit_rate`, `scripts/cost_audit.py:473-484`). The Claude-side read share, computed by hand from the same fields, is 28,284,299 / (28,284,299 + 3,345,999 + 446) = 0.894. fun-token-multi-chain AI Review 47957362071 shows 0.188, but that is OpenRouter-only (118,592 cache read vs 512,678 prompt); its Claude-side read share is about 0.84.
- A separate Claude cache-hit metric would be measurement-only. That class was rejected (line 2285) and is counted as dropped.
- **Semble.** 6 queries, 220,040 bytes (about 36.7 KB each), 36 sources, `static_dup_bytes` = 0. The query cost is roughly 9k tokens against about 309k OpenRouter prompt tokens per reviewer call (an inference: 4 bytes per token, prompt/calls). Semble adds a small amount of context with no duplication, so it is not noisy.
- **Serena.** No `SERENA_*` lines and no probes, so there is no Serena cost signal.
- **Budget signals.** `CONTEXT_BUDGET_WARN` = 0 and `BREAK_GLASS` = 0, so there is no prompt-size pressure.
- **Avoidable reruns.** `retries` is 0 on every run row.

## Reliability Improvements

**R1 — Move zero-second, job-less failures to the end of log selection** (largest coverage gain)
- **Evidence.**
  - 90 of 147 failures are 0-second `tier1_*` runs: 6 families × 15 runs, fbc_shutdown 48 and mongo-explorer 42.
  - Eight fbc_shutdown Tier 1 runs were selected for logs and returned HTTP 404 (`missing_archive`): 47979887472, 47979885939, 47979884369, 47979882801, 47979881322, 47979879649, 47971859303, 47971857447.
  - In the same window these runs were `not_selected`:
    - review failures 47955927440 (4,700 s), 47943544982 (3,997 s), 47971671203 (2,684 s), 47770401758 (2,055 s), 47878333402 (635 s) and 47915863700 (3,305 s)
    - all 17 fun-token Security Dependency Audit failures and 15 of 16 fun-token ci failures.
- **Root cause (selection logic).** `select_notable_runs_for_logs` (`scripts/collect_workflow_logs.py:1707-1713`) and `select_runs_for_log_export_categories` (`:1814-1820`) order failures only by `created_at` descending. A burst of six 0-second Tier 1 runs at 03:34Z therefore outranks every earlier failure that actually ran.
- **Exact change.** Apply a stable secondary sort, so recency order is kept within each class.
  ```python
  def _failure_log_priority(run: dict[str, Any]) -> int:
      # Zero-second failures with no job/step attribution have no log
      # archive (404); keep them, but after failures that ran
      # (workflow-optimization-2026-12-08 R1).
      point = run.get("failure_point") or {}
      if _to_int(run.get("duration_seconds"), 0) <= 0 and not point.get("job_name"):
          return 1
      return 0

  failed_runs = sorted(_sort_runs_by_created_desc([...]), key=_failure_log_priority)
  # same for error_runs in select_runs_for_log_export_categories
  ```
- **Expected impact.** About 8 more real failures get deep-dive logs per window, and the 404 noise in `errors` drops by 8–12 entries.
- **Rollback and fail-open.** The change only reorders runs; no run is excluded. If `failure_point` is missing, the duration check alone decides.
- **Finding check: new** — 12-06 report R1 (`analysis/workflow-optimization-2026-12-06.md:316-365` cites it) has no verdict yet. Line 1539 covered 404 classification only. The cause is still present at `collect_workflow_logs.py:1707-1713` and `:1814-1820`.

**R2 — Parse `REVIEWER_ATTEMPT_RESULT` into run rows and the analysis view**
- **Evidence.** Five review_autofix failures stopped at `Run reviewer models`, across fun-token-multi-chain (×2), mongo-explorer, binance-blessings and tele-funtoken-msg-scoring, with durations from 635 to 4,700 s. The context only gives job and step names.
- **Root cause (telemetry gap).** `reviewer_attempt_result_line` (`scripts/review_run_reviewers.sh:4376-4408`) emits `pass= slot= attempt= model= exit_code= duration_secs= wd_reason= stall_state= failure_class= output_bytes=`. A search of `scripts/` finds no parser in `collect_workflow_logs.py` or `cost_audit.py`. The only consumer is `ci_cancelled_rerun.py`.
- **Exact change.**
  - Add an anchored, bounded `REVIEWER_ATTEMPT_LINE` regex beside `REVIEWER_FINDINGS_LINE` (`collect_workflow_logs.py:145-151`). Match the field widths to the emitter's sanitisation (`failure_class` matches `^[a-z_]+$`, `output_bytes` is numeric).
  - Parse it in the same loop that handles `REVIEWER_FINDINGS` (around `:2157`).
  - Store up to 32 `{model, attempt, failure_class, duration_secs, wd_reason, stall_state}` entries as `run["reviewer_attempts"]`, trusted-origin runs only.
  - Copy the list in `_normalized_run_view` (`scripts/analyze_workflow_logs.py:228-264`).
  - Read-only: no new API calls.
- **Expected impact.** Each reviewer failure becomes attributable to a class such as `empty_structured_output`, `provider_request_invalid` or a watchdog stall. The impact is largest together with R1, which makes those runs selectable.
- **Rollback and fail-open.** Additive key; lines that do not match are dropped.
- **Finding check: new** — the emitter was applied for #8097 (line 1561), but collector parsing has no verdict. 12-06 R2 ("Reviewer attempt classes") is unprocessed.

**R3 — Carry `ai_memory` and `resolver_terminal` through `_normalized_run_view`**
- **Evidence.** No run row in this context has `ai_memory` or `resolver_terminal`, even though 117 runs have parsed log telemetry. Coding-workflows resolver failure 47907043250 (`Run Codex resolver, validate, stage, commit`, 780 s) is exactly the case `RESOLVER_TERMINAL exit_class=` exists for.
- **Root cause (pipeline defect).** The collector sets both keys (`collect_workflow_logs.py:2271`, `:2433`, and the cache paths at `:3167-3170`). `_normalized_run_view` (`analyze_workflow_logs.py:228-264`) copies only `log_summary`, `cost_telemetry`, `reviewer_findings` and the diagnostic status fields.
- **Exact change** (tabs, matching the file):
  ```python
  	ai_memory = run.get("ai_memory")
  	if isinstance(ai_memory, dict) and ai_memory:
  		view["ai_memory"] = dict(ai_memory)
  	resolver_terminal = run.get("resolver_terminal")
  	if isinstance(resolver_terminal, list) and resolver_terminal:
  		view["resolver_terminal"] = [dict(e) for e in resolver_terminal[:16] if isinstance(e, dict)]
  ```
  The cap of 16 mirrors `RESOLVER_TERMINAL_MAX_PER_RUN`.
- **Expected impact.** The AI Memory Health section and the resolver exit-class analysis get data instead of being blank.
- **Rollback and fail-open.** Additive keys only.
- **Finding check: recurring** — M1 `runs[].ai_memory` was applied (line 2308), and 12-02-2 AI Memory 1 was marked already-implemented (line 2334). R1 steps 1-2 (`RESOLVER_TERMINAL` parser) were applied (line 2302). This window still shows neither field reaching the analysis.

**R4 — Name the unfinished step when a failed job's terminal step succeeded**
- **Evidence.**
  - 47915863700, tele-funtoken AI Review [pr:6139], 3,305 s: `terminal_step` is "Pre-review deterministic merge-topology gate" with conclusion `success`.
  - 47957428631, fun-token Solana OFT CI, 2,812 s: `terminal_step` is "Verifiable build of the OFT program (anchor build -v)" with conclusion `success`.
- **Root cause.** When no step has a non-success conclusion, `_terminal_step_of_job` (`collect_workflow_logs.py:1291-1320`) falls back to the last step that ran. If the job then died in a step that never got a conclusion (runner loss or job timeout, an inference), that step is never named.
- **Exact change** in the additive branch of `extract_failure_point` (`:1339-1348`):
  - Add `unfinished_step`: the name of the first step after the terminal step whose `status` is not `completed` or whose conclusion is empty.
  - Add `terminal_gap_seconds`: job `completed_at` minus the terminal step's `completed_at`, clamped at 0 and omitted if either timestamp is unparsable.
  - Both come from the jobs payload the collector already fetches, so there are no new API calls.
- **Expected impact.** Long failures (here about 1.7 h of runner time) can be told apart as timeout, runner loss or post-step failure.
- **Rollback and fail-open.** Additive keys; `step_name` stays `None` for existing readers.
- **Finding check: recurring** — 12-02-2 Reliability 3 (`failure_point.terminal_step`) was applied (line 2332). This window still shows 2 failures attributed to a successful step.

**BREAK_GLASS / CONTEXT_BUDGET_WARN:** both are 0 in every row, so there is no rubric or prompt-size pressure.

**Semble fallbacks:**
- 32 `SEMBLE_FALLBACK`s are contract-test fallbacks in coding-workflows `ci` (4 per CI run, for example 47949584906 and 47935199474). These are already classified separately (line 1499) and are healthy.
- There is 1 runtime fallback: implement 47973156334 (tele-funtoken, `Run Codex implementation` failed, 1,173 s). That is 1 runtime fallback across 7 Semble-active runs, a rare fail-open rather than a masked broken rollout. Whether it relates to the failure is unknown without the log.

**Serena:** no `SERENA_FALLBACK` or `SERENA_PROBE` lines.

## AI Memory Health

- No `AI_MEMORY_TELEMETRY` data is present. There are no `ai_memory` fields in run rows and the deep-dive logs are not mounted, so retrieve hit rate, `estimated_tokens` against budget, `keyword_method` mix, `fail_open` and `enabled:false` cannot be reported.
- The cause is in the analysis pipeline, not necessarily in emission: see **R3**. The collector writes `run["ai_memory"]` (`collect_workflow_logs.py:2433`), but `_normalized_run_view` drops it.
- **Action:** apply R3, then confirm in the next window that `ai_memory` appears on review, implement and plan run rows.
  - Finding check: recurring — lines 2308 and 2334 (M1 applied / already-implemented); still absent from this window's context.

## GH API Call Audit

- No GH API call-count or rate-limit telemetry is in this window, so hotspots by workflow and step cannot be quantified.
- **Collector waste (concrete).**
  - 8 `gh api repos/shubhodeep1/fbc_shutdown/actions/runs/<id>/logs` calls returned HTTP 404 (listed in `errors`), all for 0-second Tier 1 runs. The previous window had 12 such calls (12-06 report).
  - **R1** stops spending log slots on these runs, which cuts 8–12 failed calls per collection and frees the same number of slots. This matches §14's "check first, reuse" rule: it is a reorder only, with no new calls.
  - Finding check: new — 12-06 R1 has no verdict; the cause is present at `collect_workflow_logs.py:1707-1713`.
- R2, R3 and R4 add no API calls; they only read logs and jobs payloads the collector already fetches.
- **Observation, not a recommendation.** About 90 jobs-payload fetches (`jobs_fetch_status: success`) went to Tier 1 runs that never started a job. Dropping those fetches was not proposed, because the jobs read is how `startup_failure` / pre-runner attribution works, and extra per-run reads were already debated (line 1539).

## Prompt Cache & Memory System

- **Cache hit rates.**
  - `cache_hit_rate` (OpenRouter): 0.845 fleet-wide and in review_autofix, with coverage 1.0 (8 of 8 calls reported usage).
  - Per repository: tele-funtoken 0.872, fun-token-multi-chain 0.188.
  - Per run: 47957637815 0.705, 47965314392 0.874, 47969723645 0.949, 47957362071 0.188.
- **Claude-side** (by hand, see Cost): about 0.894 read share. Cache writes were 3.35M tokens, 11.8% of cache traffic. 47969723645 alone wrote 1.28M across 8 calls, about 160k per call. That suggests per-call prefix re-creation (an inference); it is unconfirmable without logs.
- **Fragmentation.** The single low OpenRouter rate (fun-token 47957362071, round 2, 0 findings) is one sample. It is consistent with a cold first call on that PR's prefix (an inference). It does not justify a change.
- **Budget.** `CONTEXT_BUDGET_WARN` = 0, so prompt growth is not eroding cache value.
- **Recommendation.** None passes the check. Prompt-layout and cache-measurement proposals were rejected earlier (line 2285) and are counted as dropped. Memory retrieval effectiveness is unmeasurable until R3 lands.

## Orchestrator Health

- **Poller.** orchestrate_poll ran 865 times: 771 succeeded, 0 failed, 92 were cancelled. The cancelled runs are all `cancelled_before_first_step` with waits of 34–890 s (for example 47980415553, 677 s; 47979485211, 890 s; 47979710471, 850 s). The group is `ai-orchestrate-poll-${{ github.repository }}` with `cancel-in-progress: false` (`.github/workflows/orchestrate_poll.yml:125-126`), so these are pending polls replaced by newer ones. That is healthy coalescing (an inference) rather than a stall.
- **Downstream phases.** No terminal failures in orchestrate (5/5), unblock_judge_dispatch (30/30) or validate (3 success, 3 other). validate 47952886210 [tracking:6120] succeeded in 4,026 s.
- **Implement.** 4 of 327 runs failed (1.2%):
  - 47973156334: `Run Codex implementation`
  - 47895186819: `Commit changes`
  - 47889182647: `Create Pull Request`
  - 47916587966: `Run Codex implementation`
  
  None had logs selected, which is R1's coverage gap.
- **Conflict heal.** One resolver failure, 47907043250 (coding-workflows PR 10855). Its exit class is invisible because of R3.
- **Indicators to track.**
  - poller cancelled / total ratio (now 10.6%)
  - implement failure rate by step
  - `resolver_terminal.exit_class` distribution (after R3)
  - share of review failures with a `failure_class` (after R2)
- **Skipped-run volume** (clarify 339 of 409, workflow_failure_heal 559 of 560, check_failure_triage 718 of 738 skipped). This matches the trigger-filtering verdicts (lines 1740, 1857) and is dropped.

## Pipeline Flow Bottlenecks

| Stage | Queueing | Compute | Retry | Merge/conflict |
|---|---|---|---|---|
| review/autofix | wait p50 224 s / p95 1,301 s | duration p50 1,007 s / p95 4,295 s; wall p50 5,226 s; max 9,203 s (47948633850) | 0 retries | 1 resolver failure (47907043250) |
| CI (coding-workflows + consumers) | wait p50 234 s / p95 7,773 s | p50 1,036 s / p95 9,172 s | 0 | — |
| Security / audit gates (consumers) | dependency audit 1,475 / 3,923 s; npm audit 1,704 s; CodeQL 2,277 s | npm audit gate is about 99% queue (wait 1,704 s vs duration 1,719 s) | 0 | — |
| implement | wait 9 / 516 s | p95 1,982 s | 0 | 1 `Create Pull Request` failure |
| clarify → plan | mostly skipped dispatches (p50 1–2 s) | plan p95 1,108 s | 0 | — |

The shared runner queue dominates end-to-end time. It is fed by consumer gate bursts and by long coding-workflows CI runs. In-repo fixes for it were decided earlier (lines 2285, 2333) and are counted as dropped. Order of the remaining in-repo actions by end-to-end impact:

1. **R1**: gets logs for the long review and gate failures.
   - Finding check: new — 12-06 R1 has no verdict; the cause is present at `collect_workflow_logs.py:1707-1713`.
2. **R4**: identifies what killed failed runs of 3,305 s and 2,812 s.
   - Finding check: recurring — line 2332 applied; 47915863700 and 47957428631 are still unattributed.
3. **R2**: classifies reviewer-model failures, which make up 5 of the 7 review failures.
   - Finding check: new — no verdict on collector parsing; the emitter was applied (line 1561).

## Per-Repo Breakdown

### shubhodeep1/fun-token-multi-chain (truncated)
- **Bottlenecks:** gate queueing. 17 Security Dependency Audit runs averaged 1,928 s with p50 wait 1,475 s. AI Review runs took 3,122–7,309 s.
- **Failure modes:** 38 failures (3.8%):
  - Security Dependency Audit: 15 at `Enforce dependency audit gate` and 2 at `Resolve audit matrix and check lockfile coverage` (47968111961, 47976723491).
  - Solana OFT CI: 11 at `Install solana/ dependencies` (for example 47958820709, 47968170842) and 3 at `Run solana/ config tests`.
  - Review: 2 at `Run reviewer models`.
  - Implement: 2.
  - CodeQL severity gate: 1 (47974353041).
  - CI Reproducible Validation: 1 (47974353014).
- **Cost drivers:** $3.45 across 4 Claude calls; OpenRouter hit rate 0.188 (47957362071).
- **Actions:**
  1. R1, so the gate and review failures get logs.
     - Finding check: new — 12-06 R1 has no verdict; the cause is present at `collect_workflow_logs.py:1707-1713`.
  2. R2 for 47955927440 and 47943544982.
     - Finding check: new — collector parsing has no verdict; emitter at line 1561.
  3. Investigate the 11 `Install solana/ dependencies` failures in the consumer's Solana OFT CI.
     - Finding check: unverified — consumer workflow code is not in this checkout and no log was collected.

### shubhodeep1/tele-funtoken-msg-scoring (truncated)
- **Bottlenecks:** AI Review runs of 3,390–5,226 s; validate 4,026 s.
- **Failure modes:** 5 (0.5%):
  - review 47915863700 (terminal step succeeded) and 47878333402 (`Run reviewer models`)
  - implement 47973156334 (`Run Codex implementation`, with 1 Semble runtime fallback) and 47895186819 (`Commit changes`)
  - ruff exception gate 47976703739.
- **Cost drivers:** $28.17 across 24 Claude calls; the top run is 47969723645 at $13.39. OpenRouter hit rate 0.872. Semble: 3 queries, 172,068 B.
- **Actions:**
  1. R4 for 47915863700.
     - Finding check: recurring — line 2332 applied; still unattributed.
  2. R2 for 47878333402.
     - Finding check: new — collector parsing has no verdict.
  3. R3, which exposes memory and resolver telemetry for this repository's review and implement runs.
     - Finding check: recurring — lines 2302 and 2308.

### shubhodeep1/fbc_shutdown
- **Bottlenecks:** the poller is cancelled while pending (47979511022, 873 s), which is coalescing.
- **Failure modes:** 50 (13.2%):
  - 48 are 0-second Tier 1 runs in bursts at 04:26, 11:25, 11:51, 02:33 and 03:34. They line up with AI Review starts such as 47971860385 at 02:34 (an inference).
  - 2 are Qodo `PR-Agent` failures (47968444681, 47966500305).
- **Cost drivers:** none (no AI telemetry).
- **Actions:**
  1. R1. Eight of its 404 archives consumed slots.
     - Finding check: new — 12-06 R1 has no verdict; the cause is present at `:1707-1713`.
  2. Investigate the Qodo PR-Agent failures (a consumer workflow).
     - Finding check: unverified — consumer workflow, no log collected.

  Fixing the `tier1-*` files was rejected earlier (line 2306) and is not raised again.

### shubhodeep1/mongo-explorer
- **Failure modes:** 43 (12.2%): 42 are 0-second Tier 1 runs and 1 is review 47971671203 (`Run reviewer models`, 2,684 s).
- **Cost drivers:** none.
- **Actions:**
  1. R1.
     - Finding check: new — 12-06 R1 has no verdict; the cause is present at `:1707-1713`.
  2. R2 for 47971671203.
     - Finding check: new — collector parsing has no verdict.

### shubhodeep1/multi-user-ai-agent
- **Bottlenecks:** npm Audit Gate runs are about 99% runner wait (p50 1,704 s).
- **Failure modes:** 7 (2.2%). npm Audit Gate failed 5 of 5 times at `Run npm run audit:ci` (47974430071, 47672710553, 47675778998, 47810084609, 47813942816). Finalize Project 26 failed 2 of 2 times at `Verify Phase 3 parity` (47675778938, 47813942916).
- **Actions:**
  1. Fix the npm advisory flagged by `audit:ci`.
     - Finding check: unverified — consumer code, no log collected.
  2. Investigate the Finalize Project 26 Phase 3 parity failure.
     - Finding check: unverified — consumer workflow, no log collected.

### shubhodeep1/binance-blessings (truncated)
- **Failure modes:** 2 (0.2%): review 47770401758 (`Run reviewer models`, 2,055 s) and gitleaks `Scan Git history` 47770400928.
- **Actions:**
  1. R2 for 47770401758.
     - Finding check: new — collector parsing has no verdict.

### shubhodeep1/bitsafe.io
- 301 runs, 0 failures, p50 298 s, p95 2,079 s. AI Review runs took 3,545–3,772 s (for example 47671877135).
- No prioritized actions: no failure in this window supports a repository-specific finding.

### shubhodeep1/coding-workflows (truncated)
- **Bottlenecks:**
  - CI `[delta]` runs of 9,159–13,645 s (47949584906, 47949548505, 47929610470), with ci runner wait p95 7,773 s.
  - Internal Review & Autofix runs up to 9,203 s (47948633850).
- **Failure modes:** 2 (0.2%): CI quick `Drift check (generated docs)` 47973570593 and resolver 47907043250.
- **Actions:**
  1. R3, so the resolver exit class for 47907043250-type failures becomes visible.
     - Finding check: recurring — line 2302 applied; still absent from the analysis view.
  2. R1, the collector change.
     - Finding check: new — 12-06 R1 has no verdict; the cause is present at `:1707-1713`.
  3. R4, the collector change.
     - Finding check: recurring — line 2332.

## Metrics Appendix

**Data gaps**
- The run-logs directory does not exist in this sandbox, so no step logs could be read. Restoring the archive was rejected earlier (line 2286).
- Truncated repositories: tele-funtoken-msg-scoring, fun-token-multi-chain, binance-blessings, coding-workflows. No repository failed.
- 8 log archives returned 404 (fbc_shutdown Tier 1).
- No failing run row carries `log_summary`.
- `reviewer_findings` lines exist for only 4 of 523 review runs.
- There is no GH API call telemetry.
- `ai_memory` and `resolver_terminal` are dropped by the analysis view (R3).
- `analysis/recommendation-processing-report.md` was readable. The 12-04 and 12-06 optimization reports have no verdicts yet.

**Runs**

| Repo | Runs | Success | Fail | Fail rate | Cancelled | Other | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| coding-workflows* | 1,000 | 430 | 2 | 0.20% | 19 | 549 | 9 | 3,361.9 |
| tele-funtoken-msg-scoring* | 1,000 | 351 | 5 | 0.50% | 27 | 617 | 7 | 1,787.5 |
| fun-token-multi-chain* | 1,000 | 307 | 38 | 3.80% | 13 | 642 | 7 | 1,981.8 |
| binance-blessings* | 1,000 | 409 | 2 | 0.20% | 21 | 568 | 9 | 1,472.3 |
| fbc_shutdown | 380 | 268 | 50 | 13.16% | 6 | 56 | 177 | 1,652.2 |
| mongo-explorer | 352 | 250 | 43 | 12.22% | 6 | 53 | 188.5 | 1,794.1 |
| multi-user-ai-agent | 314 | 247 | 7 | 2.23% | 7 | 53 | 298 | 1,827.7 |
| bitsafe.io | 301 | 246 | 0 | 0% | 7 | 48 | 298 | 2,079 |
| **Fleet** | **5,347** | **2,508** | **147** | **2.75%** | **106** | **2,586** | **12** | **1,931** |

\* truncated

**Key families**

| Family | Runs | Fail | Fail rate | p50 s | p95 s | Runner wait p50 / p95 s |
|---|---|---|---|---|---|---|
| tier1_* (6 families) | 90 | 90 | 100% | 0 | 0 | — |
| security_dependency_audit | 17 | 17 | 100% | 1,789 | 3,428.8 | 1,475 / 3,923 |
| ci | 120 | 17 | 14.2% | 1,035.5 | 9,172 | 234 / 7,773 |
| review_autofix | 523 | 7 | 1.34% | 1,007 | 4,294.8 | 224 / 1,301 |
| npm_audit_gate | 5 | 5 | 100% | 1,719 | 1,793.6 | 1,704 / 1,790 |
| implement | 327 | 4 | 1.22% | 2 | 1,982 | 9 / 516 |
| orchestrate_poll | 865 | 0 (92 cancelled) | 0% | 408 | 1,709 | 0 / 0 |

**Cost, cache and review telemetry**

| Metric | Value |
|---|---|
| Claude calls / cost | 28 / $31.62 (review_autofix 26 / $30.47; implement 2 / $1.15) |
| Claude input / output / cache read / cache write | 446 / 240,164 / 28,284,299 / 3,345,999 |
| OpenRouter calls (usage available / unavailable) | 8 (8 / 0) |
| OpenRouter prompt / completion / cache read / total | 2,470,416 / 58,108 / 13,435,648 / 15,964,172 |
| `cache_hit_rate` (OpenRouter), coverage | 0.844687, 1.0 |
| Claude-side read share (computed by hand) | 0.894 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (fleet, 110 samples) | 2,000 / 12,432,510 |
| review_autofix `wall_clock_p50_ms` / `p99_ms` | 5,226,000 / 9,115,700 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Reviewer findings | sonnet-5.5: raised 5, lone 2 (0 accepted / 0 rejected); glm-5.3-flash: raised 5, lone 2 (1 accepted / 1 rejected); 4 runs with lines |

**GH API**

| Signal | Value |
|---|---|
| Log-archive 404s (fbc_shutdown Tier 1) | 8 |
| Jobs fetches on 0-second Tier 1 runs | about 90 (`jobs_fetch_status: success`) |
| Rate-limit or retry telemetry | not present |

**Semble / Serena / MCP**

| Metric | Value |
|---|---|
| Semble queries / bytes / sources / static_dup | 6 / 220,040 / 36 / 0 |
| Semble bootstraps (ok / failed / unused) / total ms | 6 (6 / 0 / 0) / 120,843 (about 20.1 s each) |
| Semble fallbacks: contract-test / runtime | 32 (coding-workflows ci) / 1 (implement 47973156334) |
| Per repo | coding-workflows 2 queries, 22,110 B; tele-funtoken 3 queries, 172,068 B; fun-token 1 query, 25,862 B |
| Serena queries / fallbacks / response bytes | 0 / 0 / 0 |
| MCP availability, Serena | probe_ok 0 / probe_failed 0 / probe_skipped 0 |
| Other MCP servers observed | none |

**Findings check**

| Status | Count |
|---|---|
| new | 2 (R1, R2) |
| recurring | 2 (R3, R4) |
| reopened | 0 |
| unverified | 4 (Solana dependency install, npm audit, Finalize Project 26, Qodo PR-Agent) |
| dropped: already fixed on this ref | 2 (Tier 1 family classification, line 2305; Semble contract-test / runtime split, line 1499) |
| dropped: previously decided | 6 (Tier 1 consumer fix, line 2306; fun-token dependency audit, line 2333; skipped-run noise, lines 1740/1857; cache / Claude-side hit-rate measurement, line 2285; Semble index cache, lines 2297/2327; runner queue-time separation, lines 2285/2337) |

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 4 of 523 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-sonnet-5.5` | 4 | 5 | 2 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 5 | 2 | 1 | 1 |
