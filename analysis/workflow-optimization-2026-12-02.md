<!-- workflow-log-analysis: window_start=2026-11-28T18:04:50Z window_end=2026-12-02T07:23:52Z run=46830321784 -->
## Executive Summary

- **Data gaps (read first).** `coverage.repositories_truncated` lists **shubhodeep1/tele-funtoken-msg-scoring**, **shubhodeep1/fun-token-multi-chain**, **shubhodeep1/binance-blessings** and **shubhodeep1/coding-workflows** (`page_limit_reached: true`). Only part of their runs are listed. `repositories_failed` is empty, and `insufficient_data` is false. The run-logs folder (`/home/runner/work/_temp/workflow-log-output`) does not exist in this sandbox, as in the 2026-11-29 report. All evidence below comes from `analysis_context.json`, the `log_summary` fields, and the current repository code.
- **Root cause of the missing logs is a code defect, not artifact state (Reliability 1).** In `.github/workflows/workflow-log-analysis.yml`, the read-only log mount reaches only the codex fallback (`wla_codex_analyze`, line 1909, `--include`). The Claude call at lines 1934-1935 never sets `AI_ENGINE_INCLUDE_PATHS`, which `scripts/ai_engine.sh:568-573` turns into `--include` mounts. So every Claude-engine analysis runs without the deep-dive logs, and `wla_logs_missing` stays `false`, so no data-gap line is inserted. Every deep-dive run with `log_download_status: success` was unreadable in this window, including 46824046937, 46828578229, 46629011474, 46649295140, 46811650319 and 46802743922. Impact: it restores root-cause evidence for all the failure classes below. Confidence: high.
- **AI review failures: 53 of 812 runs (6.5%), and 29 of them carry no failing step.** 29 consumer `review / codex-agent` failures have `step_name: null` (tele-funtoken 19, binance-blessings 8, fun-token 2; durations 960-7,261 s, all well under the job's `timeout-minutes: 240`). Another 20 failed at `Run reviewer models`, 18 of them in coding-workflows between 2026-12-02 00:46 and 06:21. The collector returns `None` when a failed job has no `failure` step (`scripts/collect_workflow_logs.py:1110-1115`). Reliability 2 adds a hint field for that case. Impact: a named step for about 55% of review failures. Confidence: high on the gap, unknown on the root cause.
- **79 of 179 failures are invisible to this analysis (Reliability 3).** `failing_runs` is sorted by duration and capped at 100 (`scripts/analyze_workflow_logs.py:536-563`, `RUN_LIST_CAP = 100`). As a result, `memory_maintenance` (6 of 6 failed, monthly cron `0 3 1 * *`) and the four `tier1_*` families (16 of 16 failed, all at 0 s) have no row at all. Confidence: high.
- **CI is the largest coding-workflows failure class: 18 of 93 runs failed (19.4%).** Ten listed failures are in `tests-system-python (N)` / `System-Python test shard`, 4 of them on scheduled `main` runs (46811650319, 46802743922, 46774150593, 46803070095). The runs took 4,688-8,935 s against a 20-minute job budget. Inference: queueing dominates CI wall clock. The root cause cannot be read without logs (see Reliability 1). Confidence: high on counts, low on cause.
- **Semble works but each bootstrap is costly (Speed 1).** 10 bootstraps took 702,138 ms in total (about 70 s each) to serve 10 queries of 153,131 bytes (about 15.3 KB each). There were 0 runtime fallbacks; all 8 fallbacks came from CI contract tests. Impact: an estimated 40-100 s per review run that bootstraps. Confidence: medium.
- **Check-failure triage still leaves a false `##[error]` (Reliability 4).** Run 46829179879 logged "Can't find 'action.yml' … under '.codex-workflow-src/.github/actions/install-claude'". The cause is still present at `check_failure_triage.yml:656-662`. Impact: low, but it removes noise that heal and triage read. Confidence: high.

## Speed Optimizations

1. **Reuse the Semble install across review runs, after splitting install time from index time.** Critical path.
   - Evidence: `review_autofix` (the only family that bootstraps Semble):
     - Bootstrap total: `semble_bootstraps=10`, `semble_bootstrap_ms_total=702138`, none failed or unused.
     - Per-run bootstrap time: 89,850 ms (46629011474), 104,832 ms (46630705901), 73,439 ms (46828578229), 58,548 ms (46824046937), 40,882 ms (46816553648).
     - Each bootstrap served exactly one query: `semble_query_calls=10`.
   - Root cause: every run builds the wrapper and the index from scratch. `scripts/semble_helpers.sh:223-284` has no cache across runs, only a per-run state file (line 13). The `SEMBLE_BOOTSTRAP` line already carries `install_ms=` and `index_ms=` (lines 280 and 284). `scripts/cost_audit.py` adds them up only as `semble_bootstrap_ms_total`, so nobody can tell which half dominates.
   - Exact change:
     - (a) Add additive `semble_bootstrap_install_ms_total` and `semble_bootstrap_index_ms_total` fields beside `semble_bootstrap_ms_total`. They go in `RUN_COST_TELEMETRY_FIELDS`, `AGGREGATABLE_COST_FIELDS` and the two aggregation tuples in `scripts/cost_audit.py`.
     - (b) If install dominates, cache the built wrapper directory with `actions/cache`, keyed on `hashFiles('scripts/build_semble_wrapper.sh')`. The per-PR-head index build stays as it is. The cache restore fails open to today's path.
   - Estimated saving: an estimated 40-100 s per review run that bootstraps. Only 10 of 17 review runs with log telemetry bootstrapped, so the window-wide total is not established.
   - Risk: low for (a), which is additive. Low-medium for (b): a stale wrapper is bounded by the script-hash key.
   - Finding check: new — the processing report lists `orchestrate-poll-setup-tax-reduction` as "Intentionally deferred" ("the broader Semble/bootstrap reuse work has not [landed]", report line 359). The cause is still present in `scripts/semble_helpers.sh`.

2. **Skip the full clone in `heal-pr-reconcile` when there is no heal issue.** Micro-optimization that also relieves the runner pool.
   - Evidence: run 46829272887 (Internal: Cancel on PR Close).
     - `heal-pr-reconcile` waited about 85 s for a runner ("All GitHub-hosted runners … are busy").
     - It then ran a full `fetch-depth: 0` checkout of `main` with all tags.
     - It ended with `WORKFLOW_HEAL_PR_RECONCILE noop reason=no_heal_issue pr=10490 merged=true`.
   - Root cause: `.github/workflows/internal-cancel-on-pr-close.yml:45-50` always clones the full history before `scripts/workflow_failure_heal_pr_reconcile.sh`. The script's first action is a single paginated GET of open `ai:workflow-heal` issues (header, lines 29-31), and full history is needed only when a heal PR is acted on.
   - Exact change: add a step before checkout that lists open `ai:workflow-heal` issues whose body carries `<!-- workflow-failure-heal:source=<repo>#<PR> -->`. Gate the checkout and reconcile steps on a non-zero match. On an API error, fail open to the current full path.
     - Do not make the clone shallow: the merged-source path merges `refs/pull/<n>/head` and needs a merge base.
     - API count: on the common noop path the script's own listing is skipped, so the net change is 0 calls. On the rare match path it is +1 call. Document this above the call per §14.
   - Estimated saving: one full clone per closed PR. The magnitude is unknown because step timings are not visible.
   - Risk: low. The lookup must match the script's label and marker exactly.
   - Finding check: new — no prior verdict covers this job. The cause is present at `internal-cancel-on-pr-close.yml:45-54`.

## Cost Optimizations

1. **Semble bootstrap runner-minutes.** Same change as Speed 1.
   - Evidence: 702,138 ms of bootstrap bought 153,131 bytes of context (about 4.6 s of bootstrap per KB).
   - Semble context is a small part of each prompt: about 15.3 KB per query against an average of 117,403 prompt tokens per OpenRouter call (5,400,546 / 46).
   - Semble is not inflating prompts (`semble_static_dup_bytes_total=0`, `semble_echo_lines_dropped=0`, 6.6 sources per query). The cost is runner time, not tokens.
   - Quality risk: none for (a). For (b), the index is still built per head.
   - Finding check: new — same deferred entry as Speed 1 (report line 359).

No token-level change is recommended this window:
- Model selection and caching:
  - `codex_calls=0`; all 46 OpenRouter calls had usage available.
  - The low cache-hit runs are first-round or single-call runs: 46819398689 round 1 (0.011), 46828578229 (0.0005), 46629011474 (0.0), 46824046937 (0.0). Later rounds are warm: 46816542823 round 4 (0.832), 46772036820 round 3 (0.590).
  - Prefix and cache experiments were rejected before (2026-10-06 Cost rows).
- Failed reviews spent tokens before failing: 101,758 (46629011474), 86,380 (46824046937) and 261,323 (46828578229, including 81,025 cache-write tokens never reused). Removing that waste depends on the root cause that Reliability 1 and 2 will expose.

## Reliability Improvements

1. **Mount the run-logs folder for the Claude engine in workflow-log analysis.** Diagnostic coverage; unblocks every other root cause.
   - Failure evidence:
     - The folder is missing in this window and in `analysis/workflow-optimization-2026-11-29.md` (its Executive Summary, line 3), while the prompt says it is "Mounted read-only in the sandbox at this path".
     - Deep-dive runs with `log_download_status: success` were unreadable: 46811650319, 46802743922, 46629011474, 46649295140, 46824046937, 46828578229, 46830580407, 46830201835, 46824165811.
   - Root cause category: configuration defect (engine parity).
     - `workflow-log-analysis.yml:1826` builds `wla_run_logs_include_args=(--include "${RUN_LOGS_DIR}")`, but only `wla_codex_analyze` (line 1909) uses it.
     - The Claude branch (lines 1934-1935) calls `claude_run_selected` without `AI_ENGINE_INCLUDE_PATHS`, the variable `scripts/ai_engine.sh:568-573` reads for `--include`.
     - Because the logs exist on the host, `wla_logs_missing` stays `false`, so the fixed data-gap line is not inserted either.
   - Exact fix:
     ```bash
     AI_ENGINE_INCLUDE_PATHS="${RUN_LOGS_DIR}" AI_ENGINE_MODEL_HINT="${WORKFLOW_EDITOR_MODEL}" AI_ENGINE_EFFORT_HINT="" \
       claude_run_selected LOG_ANALYSIS "${CODEX_PROMPT_FILE}" "${REPORT_FILE}" "${PWD}" -- wla_codex_analyze
     ```
     `RUN_LOGS_DIR` is already empty when the logs are missing, unsafe or unstaged, so an empty value yields no mount. The pool-overlap guard (`_ai_engine_pool_isolated`, `ai_engine.sh:383-389`) still runs before the snapshot, so a misconfigured path fails closed.
   - Expected impact: deep-dive evidence for all 179 failures' selected runs, starting with the 20 `Run reviewer models` failures. The watchdog already writes `idle_timeout`, `max_wall`, `max_steps` and `tool_repeat` reasons (`scripts/review_run_reviewers.sh:4621-4664`), so no new reviewer logging is needed.
   - Rollback / fail-open: unset the variable to restore today's behavior. The analysis still publishes without logs.
   - Finding check: reopened — `analysis/recommendation-processing-report.md` (2026-10-08 entry, "Restoring the full-log archive") rejected this as "runtime artifact state, not a code defect". This window shows a code defect: the Claude path never passes the mount, and the gap repeats across consecutive reports.

2. **Name the last step of a failed job that has no `failure` step.** Diagnostic addition in the collector.
   - Failure evidence: 29 of 53 `review_autofix` failures have `failure_point.step_name: null` with `jobs_fetch_status: success`.
     - tele-funtoken (19): 46629011474, 46649295140, 46651318976, 46652083593, 46777349747, 46670376747, 46704133600, 46660989338, 46763551255, 46656538971, 46660818024, 46676763517, 46696729763, 46703305657, 46700853005, 46800936378, 46738604769, 46697145281, 46707670538.
     - binance-blessings (8): 46653877766, 46584826548, 46673739776, 46680924085, 46653750362, 46593905382, 46624985326, 46612146649.
     - fun-token (2): 46668397117, 46710631645.
     - None is near the 240-minute job timeout (maximum 7,261 s).
   - Root cause category: observability gap. `extract_failure_point` (`scripts/collect_workflow_logs.py:1110-1115`) returns `None` when steps ran but none concluded `failure`. That case covers a lost runner, or a step that is `timed_out`, `cancelled` or unfinished.
   - Exact fix: add an additive field, `failure_point_hint`, to the row built in `compute_run_metrics` (`collect_workflow_logs.py:1195-1221`) and carry it through `_normalized_run_view` in `scripts/analyze_workflow_logs.py`:
     ```python
     def _failed_job_last_step(jobs):
         for job in jobs:
             if (job.get("conclusion") or "").lower() != "failure":
                 continue
             steps = [s for s in job.get("steps") or [] if isinstance(s, dict)]
             for s in steps:
                 if (s.get("conclusion") or "").lower() in {"timed_out", "cancelled"}:
                     return {"step_name": s.get("name"), "step_conclusion": s.get("conclusion")}
             started = [s for s in steps if s.get("started_at") and not s.get("conclusion")]
             if started:
                 return {"step_name": started[-1].get("name"), "step_conclusion": "unfinished"}
         return None
     ```
     `failure_point` and `symptom_step` stay unchanged (§10).
   - Expected impact: a step name or the `unfinished` state (runner lost) for about 55% of review failures, with no extra API calls (it reuses the jobs payload already fetched).
   - Rollback: the field is additive and can be ignored by readers.
   - Finding check: new — no processing-report verdict covers failure points of jobs with no failed step. The cause is present at `collect_workflow_logs.py:1114`.

3. **Keep at least one failing run per (repository, family) in `failing_runs`.**
   - Failure evidence:
     - 179 failures, of which 100 are listed.
     - `memory_maintenance` (6 runs, 6 failures, p50 152.5 s) and `tier1_mcp_inspector`, `tier1_observability_daily`, `tier1_portfolio_analyst` and `tier1_workflow_health_manager` (4 runs each, all failed in 0 s) appear only as aggregates.
     - The 0-second failures look like startup or workflow-file failures (inference). Neither `tier1_*` nor `security_dependency_audit` / `opbnb` workflows exist in this checkout, so their repository cannot be identified.
   - Root cause category: reporting coverage. `analyze_workflow_logs.py:539` sorts by `duration_seconds` and `:563` keeps the first `RUN_LIST_CAP = 100`.
   - Exact fix: before the duration fill, reserve one row (the longest) per `(repository, workflow_family)` with `conclusion == failure`, then fill the rest by duration. The cap stays at 100, and the output shape is unchanged.
   - Expected impact: every failing family is attributable to a repo and run ID. In this window that covers the 22 rows from 5 families that have no listed run.
   - Rollback: revert the sort. There is no schema change.
   - Finding check: new — the processing report has no verdict on `failing_runs` selection. The 2026-10-08 success-sample reserve (PR 9132) covers the collector's log selection, not this list.

4. **Keep `install-claude` through the check-failure-triage cleanup.**
   - Failure evidence: run 46829179879 logged `##[error]Can't find 'action.yml', 'action.yaml' or 'Dockerfile' under '.codex-workflow-src/.github/actions/install-claude'` during post-job cleanup. The run itself succeeded.
   - Root cause category: lifecycle bug.
     - Line 479 uses the local `install-claude` action, which wraps `actions/cache@v5` and `actions/setup-node@v7`, both with post steps (`.github/actions/install-claude/action.yml:27,32`).
     - The staging step keeps only `claude-pool-token` (`check_failure_triage.yml:653-660`). No other workflow prunes this way.
   - Exact fix:
     ```bash
     find .codex-workflow-src/.github/actions -mindepth 1 -maxdepth 1 ! -name claude-pool-token ! -name install-claude -exec rm -rf {} +
     ```
     Also update the comment at lines 653-655 to name both post actions. `tests/test_claude_engine_utility_roles.py:427` asserts only that `! -name claude-pool-token` is present, so it still passes.
   - Expected impact: removes a false error line from every Claude-engine triage run, and lets the npm cache save on a miss.
   - Rollback: one-line revert. The model sandbox never includes `.codex-workflow-src` (line 655).
   - Finding check: new — the processing report (last entry 2026-10-08) has no verdict. The fix was already proposed in `analysis/workflow-optimization-2026-11-29.md` and 7 earlier unprocessed reports, and the cause is present at line 660.

5. **Review checkout failures in consumers: read the existing stage code once logs mount.**
   - Failure evidence: `review / codex-agent` failed at `Checkout PR head branch` in fun-token 46352795025 (5,217 s) and 46347455004 (PR 955), and in fbc_shutdown 46262563073.
   - Root cause category: unknown. The `REVIEW_HEAD_CHECKOUT stage=<code>` line exists (`scripts/review_autofix_step_checkout_pr_head_branch.sh`).
   - Exact fix: no code change. After Reliability 1, group these runs by `stage=`, then decide.
   - Expected impact: 3 runs.
   - Finding check: recurring — 2026-10-08 Speed #1 / Reliability #2 (review checkout diagnostics) is `applied`, and this window still shows checkout failures in consumers that pin `e6384379`.

`SEMBLE_FALLBACK`, `SERENA_FALLBACK`, `SERENA_PROBE`, `BREAK_GLASS` and `CONTEXT_BUDGET_WARN`:
- All 8 Semble fallbacks are contract-test fallbacks in CI (46811650319: 4, 46802743922: 4); there were 0 runtime fallbacks. This is healthy fail-open, not a masked rollout.
- Serena logged no probes, queries or fallbacks.
- `break_glass_count=0` and `context_budget_warn_count=0`, so there is no policy or prompt-size pressure.

## AI Memory Health

- No `AI_MEMORY_TELEMETRY:` lines are visible. Several `log_summary` entries state this explicitly (46829279780, 46829279682, 46830187852), and the deep-dive folder is unavailable. So retrieve hit rate, `estimated_tokens` against budget, the `keyword_method` mix, `fail_open` entries and push retries cannot be measured.
- `memory_maintenance` failed in 6 of 6 runs (avg 165.5 s). The internal wrapper runs monthly (`internal-memory-maintenance.yml:5`, `0 3 1 * *`). Inference: all six fired on 2026-12-01 and share one cause, but no run ID is listed.

1. Surface the memory-maintenance failures (through Reliability 3) and read them with the logs mounted (Reliability 1). Then check `retrieve` and `compact` emission in those runs.
   - Finding check: new — same evidence as Reliability 3. No prior verdict covers `memory_maintenance` failure visibility.

## GH API Call Audit

`GH_PAT_BUDGET` evidence (no HTTP 429 or secondary rate limit seen in any summary):

| Run | Workflow / job | calls_in_job | paginated | remaining |
|---|---|---|---|---|
| 46829928884 | review_autofix_sweep / sweep | 115 (pat 114, github_token 1) | 35 | 4,897 |
| 46830465661 | heal intake / intake | 23 | 3 | 4,682 |
| 46829179678 | heal intake / intake | 6 | 1 | 4,962 |
| 46829272857 | post-merge-validate-dispatch | 2 | 0 | 4,802 |
| 46829179879 | check triage / resolve-final-ci-pr | 1 (pulls) | — | — |

- The sweep is the largest per-job consumer (115 calls per tick). The prior verdict "Speed 3 and the GH API sweep prefetch — already-implemented" (report line 1401) covers its single paginated snapshot. Nothing in this window shows redundancy beyond that.
- Speed 2 is API-neutral on the noop path (+1 call only when a heal issue matches) and documents that per §14.
- No new batching recommendation this window. Per-endpoint counters were rejected before as instrumentation only (2026-10-06 GH API row).

## Prompt Cache & Memory System

| Scope | cache_hit_rate | cache read / write tokens | prompt tokens |
|---|---|---|---|
| All | 0.800751 | 24,764,343 / 761,517 | 5,400,546 |
| coding-workflows | 0.689093 | 5,730,240 / 0 | 2,585,385 |
| tele-funtoken-msg-scoring | 0.85526 | 10,883,376 / 343,662 | 1,498,186 |
| binance-blessings | 0.846351 | 8,150,599 / 336,830 | 1,142,849 |
| fun-token-multi-chain | 0.000501 | 128 / 81,025 | 174,126 |

- Hit rate tracks the review round, not prefix instability:
  - Round 1 (46819398689, PR 10512): 0.011.
  - Rounds 3-4: 0.569-0.832 (46802560088, 46772036820, 46816542823).
  - Long multi-call runs: 0.86 (46630705901: 12.7M tokens over 8 calls).
- coding-workflows reports `or_cache_write_tokens=0` over 25 calls. Inference: those providers do not report writes, so per-repo write-to-read ratios are not comparable.
- fun-token's 0.0005 comes from one failed run (46828578229). Its 81,025 cache-write tokens were never read, which is waste caused by the failure, not fragmentation.
- `context_budget_warn_count=0`, so prompt growth is not eroding cache value.
- No new recommendation. Prefix restructuring and cache experiments were rejected before (2026-10-06 "Exec 5 / Cost 2-4"), and this window shows no defect.

## Orchestrator Health

- **Poller:** 1,681 runs; 1,495 succeeded, 186 cancelled (11.1%), 0 failed; p50 607 s, p95 2,264 s.
  - Cancellations are concurrency-group replacements (e.g. 46831992108, `cancelled_before_first_step`). Cancellation diagnostics were rejected before (report line 1284).
  - The poll step took about 21 min in 46828860591 (1,307 s). Truncation hides `ORCH_POLL_CYCLE_SUMMARY`, which Reliability 1 would expose.
- **Dependency wait:** issue 9865 resumed after about 3.7 days (`AI_DEPENDENCY_WAIT_RESUMED_V1 … since=2026-11-28T13:38:53Z outcome=answer`), and plan 46829333369 ran 641 s.
- **Acceptance signals:**
  - PR 10462 carries `ai:acceptance-unmet` (46830187472).
  - PR 10490's post-merge summary shows `tests/test_claude_pool_token.py` "unmet", with many `tests/test_review_*.py` files listed as `timeout` (46829272857).
  - Track as an indicator: count of `ai:acceptance-unmet` PRs per day.
- **Healthy:**
  - `unblock_judge_dispatch` 149 of 149 succeeded.
  - No resolver-loop failures this window (13 in the 2026-11-29 report).
  - `retries=0` on every listed run.
- **Skipped fan-out:**
  - clarify 199/225, plan 174/197, implement 179/198 and clarify-respond 192/199 runs were skipped. Example: 4 skipped runs for issue 10507 at 07:15:00 (46831105835, 46831106108, 46831105654, 46831106110).
  - The router that would remove this is a non-goal (D19, `docs/plans/reduce-actions-run-volume-plan.md:43-45`), so it is not raised.
- Indicators to track: poller cancelled share, `ORCH_POLL_CYCLE_SUMMARY` wall versus sleep time, and dependency-wait age.

## Pipeline Flow Bottlenecks

| Stage | Runs (success / skipped-other / fail) | p50 / p95 (s) | Dominant overhead |
|---|---|---|---|
| clarify | 225 (26 / 199 / 0) | 1 / 456 | skipped fan-out |
| plan | 197 (23 / 174 / 0) | 2 / 760 | one long `plan` step (46829333369: about 10 min) |
| implement | 198 (19 / 179 / 0) | 2 / 779 | skipped fan-out |
| review_autofix | 812 (752 / 1 / 53) | 780.5 / 4,371.7 | compute + failure reruns; logged wall p50 6,031,000 ms |
| CI | 93 (71 / 0 / 18), 4 cancelled | 413 / 5,389 | queueing for 32 shard slots + shard failures |
| validate | 9 (4 / 4 / 1) | 597 / 5,339 | 46630290065: 6,006 s |
| orchestrate_poll | 1,681 (1,495 / 0 / 0), 186 cancelled | 607 / 2,264 | queue + long poll step |

- **Queueing** dominates short jobs:
  - 46829279780 waited 7m04s of 438 s, 46829279339 6m48s of 426 s, 46829272887 7m20s of 490 s.
  - 46830465661 waited about 15 min of 998 s, and 46829179879 waited about 8m55s across 3 jobs.
  - Every summary cites "All GitHub-hosted runners … are busy". Runner capacity is a plan non-goal (line 46).
- **Compute:**
  - Review runs: 1-2 h for multi-round PRs (46816553648 7,380 s; 46816542823 6,117 s).
  - Semble bootstrap: about 70 s per bootstrapping run.
- **Retry:** no run re-attempts (`retries=0`). Rework instead shows up as repeated review rounds on the same PR (10462: 46772036820, 46799877986, 46816553648).
- **Merge/conflict:** no resolver failures this window.
- **Fixes in order of end-to-end impact:**
  1. Mount logs for the Claude engine (Reliability 1). Finding check: reopened — 2026-10-08 "Restoring the full-log archive" rejected as artifact state; the Claude path at `workflow-log-analysis.yml:1934-1935` lacks the mount.
  2. Name the step of failed jobs with no failed step (Reliability 2). Finding check: new — `collect_workflow_logs.py:1114`.
  3. Reserve one failing row per family (Reliability 3). Finding check: new — `analyze_workflow_logs.py:539,563`.
  4. Semble install reuse (Speed 1). Finding check: new — deferred entry at report line 359.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Top bottlenecks:** CI wall clock 4,688-8,935 s on failing runs against a 20-minute shard budget, and runner queues of 1.5-15 min.
- **Top failure modes:**
  - 83 failures (8.3% of 1,000 runs).
  - CI system-Python shards: 46811650319 (16), 46802743922 (8), 46816813315 (16), 46774150593 (8), 46788698933 (8), 46791153581 (8), 46803070095 (11), 46775902929 (27), 46787103059 (18); canary 46795432538 (8).
  - 18 `Run reviewer models` failures.
  - Copilot `Processing Request (Linux)` failures (46830580407, 46830201835, 46830151865, 46829293456).
  - Inference: `NR % 32` sharding moves one failing test to a new shard index as tests are added, so shard numbers 8 → 16 may be one cause.
- **Highest-cost drivers:** 25 OpenRouter calls with 8,471,971 total tokens (hit rate 0.689), and Semble at 6 bootstraps / 368,777 ms.
- **Top 3 prioritized actions:**
  1. Mount logs for the Claude engine to root-cause the shard and reviewer failures (Reliability 1). Finding check: reopened — 2026-10-08 artifact-state rejection answered by the code defect at `workflow-log-analysis.yml:1934-1935`.
  2. Keep `install-claude` in the triage cleanup (Reliability 4). Finding check: new — `check_failure_triage.yml:660`; run 46829179879.
  3. Skip the full clone in a noop heal-pr-reconcile (Speed 2). Finding check: new — `internal-cancel-on-pr-close.yml:45-54`; run 46829272887.

### shubhodeep1/tele-funtoken-msg-scoring
- **Top bottlenecks:** review runs of 4,016-7,944 s (46628115419, 46630705901), and validate 46630290065 at 6,006 s.
- **Top failure modes:** 29 failures (2.9%). 19 `review / codex-agent` failures with no step name, 1 `Run reviewer models` (46681710602), and 9 Copilot `pre_runner_failure`.
- **Highest-cost drivers:** 12,821,704 OpenRouter tokens over 9 calls (hit rate 0.855), and Semble at 194,682 ms over 2 bootstraps.
- **Top 3 prioritized actions:**
  1. Name the step for the failed codex-agent jobs (Reliability 2). Finding check: new — 19 null-step runs here; `collect_workflow_logs.py:1114`.
  2. Mount logs so deep-dives 46629011474 and 46649295140 are readable (Reliability 1). Finding check: reopened — same as above.
  3. Semble install reuse (Speed 1). Finding check: new — deferred entry at report line 359.

### shubhodeep1/fun-token-multi-chain
- **Top bottlenecks:** runner queue of 3m37s in 46829588548.
- **Top failure modes:** 19 failures (1.9%).
  - `Security Dependency Audit` gate: session-server 46650258961, 46736697860, 46824165811, 46818049403; price-keeper 46682693990, 46698454353.
  - `opBNB Migration Credit` step 009: 46641421139, 46652472492, 46668944868.
  - Checkout PR head: 46352795025, 46347455004.
  - `Run reviewer models`: 46828578229.
- **Highest-cost drivers:** 261,323 tokens in one failed review with hit rate 0.0005.
- **Top 3 prioritized actions:**
  1. Triage the dependency-audit gate failures in the consumer. Keep the gate fail-closed (§6). Finding check: unverified — the gate workflow is not in this checkout, so its current code could not be read.
  2. Review the failed opBNB credit runs. This is a money path, so confirm idempotent retry before any re-run. Finding check: unverified — the workflow is not in this checkout.
  3. Classify the checkout failures through `REVIEW_HEAD_CHECKOUT stage=` once logs mount (Reliability 5). Finding check: recurring — 2026-10-08 checkout diagnostics `applied`; failures persist.

### shubhodeep1/binance-blessings
- **Top bottlenecks:** review 46636388034 took 6,544 s.
- **Top failure modes:** 17 failures (1.7%). 8 codex-agent failures with no step name, 1 `review / gate` failure (46631971476), and Copilot `pre_runner_failure`.
- **Highest-cost drivers:** 9,752,041 OpenRouter tokens (hit rate 0.846).
- **Top 3 prioritized actions:**
  1. Name the step for the failed codex-agent jobs (Reliability 2). Finding check: new — 8 null-step runs; `collect_workflow_logs.py:1114`.
  2. Mount logs (Reliability 1). Finding check: reopened — same as above.
  3. Semble install reuse (Speed 1). Finding check: new — deferred entry at report line 359.

### shubhodeep1/mongo-explorer
- **Top bottlenecks:** review 46373802479 took 5,877 s.
- **Top failure modes:** 14 failures (2.9%), including validate 46353381959 at `Enforce validation outcome`. The rest are not listed.
- **Highest-cost drivers:** no token telemetry was captured.
- **Top 3 prioritized actions:**
  1. Reserve one failing row per family so the unlisted failures are attributable (Reliability 3). Finding check: new — `analyze_workflow_logs.py:563`.
  2. Mount logs (Reliability 1). Finding check: reopened — same as above.
  3. Name the step for failed jobs with no failed step (Reliability 2). Finding check: new — `collect_workflow_logs.py:1114`.

### shubhodeep1/multi-user-ai-agent
- **Top bottlenecks:** poller 46354281749 took 4,107 s.
- **Top failure modes:** 2 failures (0.4%), not listed.
- **Highest-cost drivers:** no token telemetry was captured.
- **Top 3 prioritized actions:**
  1. Reserve one failing row per family (Reliability 3). Finding check: new — `analyze_workflow_logs.py:563`.
  2. Mount logs (Reliability 1). Finding check: reopened — same as above.
  3. Name the step for failed jobs with no failed step (Reliability 2). Finding check: new — `collect_workflow_logs.py:1114`.

### shubhodeep1/fbc_shutdown
- **Top bottlenecks:** pollers 46378328654 (4,378 s) and 46354160053 (4,303 s).
- **Top failure modes:** 14 failures (2.7%), including the checkout failure 46262563073.
- **Highest-cost drivers:** no token telemetry was captured.
- **Top 3 prioritized actions:**
  1. Classify the checkout failure through its stage code (Reliability 5). Finding check: recurring — 2026-10-08 checkout diagnostics `applied`; run 46262563073.
  2. Reserve one failing row per family (Reliability 3). Finding check: new — `analyze_workflow_logs.py:563`.
  3. Mount logs (Reliability 1). Finding check: reopened — same as above.

### shubhodeep1/bitsafe.io
- **Top bottlenecks:** reviews 46374039437 (6,026 s) and 46382244057 (5,230 s).
- **Top failure modes:** 1 failure (0.2%), not listed.
- **Highest-cost drivers:** no token telemetry was captured.
- **Top 3 prioritized actions:**
  1. Reserve one failing row per family (Reliability 3). Finding check: new — `analyze_workflow_logs.py:563`.
  2. Mount logs (Reliability 1). Finding check: reopened — same as above.
  3. Semble install reuse (Speed 1). Finding check: new — deferred entry at report line 359.

## Metrics Appendix

**Runs by repository**

| Repo | Runs | Success | Fail (rate) | Cancelled | Other | p50 / p95 (s) |
|---|---|---|---|---|---|---|
| coding-workflows | 1,000 | 396 | 83 (8.3%) | 12 | 509 | 11 / 3,596.75 |
| tele-funtoken-msg-scoring | 1,000 | 472 | 29 (2.9%) | 30 | 469 | 53.5 / 2,393.6 |
| fun-token-multi-chain | 1,000 | 623 | 19 (1.9%) | 39 | 319 | 255.5 / 2,225.6 |
| binance-blessings | 1,000 | 513 | 17 (1.7%) | 23 | 447 | 102.5 / 1,903.85 |
| fbc_shutdown | 517 | 464 | 14 (2.7%) | 26 | 13 | 353 / 1,958.6 |
| mongo-explorer | 488 | 438 | 14 (2.9%) | 25 | 11 | 305 / 2,521.5 |
| multi-user-ai-agent | 500 | 452 | 2 (0.4%) | 30 | 16 | 383 / 2,145.3 |
| bitsafe.io | 499 | 453 | 1 (0.2%) | 29 | 16 | 417 / 2,440.5 |
| **Total** | 6,004 | 3,811 | 179 (3.0%) | 214 | 1,800 | 222 / 2,392 |

**Failures by family:** copilot_pull_request_reviewer 73/125 (58.4%); review_autofix 53/812 (6.5%); ci 18/93 (19.4%); tier1_* 16/16; security_dependency_audit 7/8; memory_maintenance 6/6; opbnb_migration_credit 3/5; validate 1/9; nightly_validation_selftest 1/1; finalize_project_26 1/1.

**Review failure points (53):** codex-agent with no step 29; `Run reviewer models` 20; `Checkout PR head branch` 3; `review / gate` 1.

**Tokens and telemetry**

| Metric | Value |
|---|---|
| `or_calls` (usage available / unavailable) | 46 (46 / 0) |
| Prompt / completion tokens | 5,400,546 / 381,333 |
| Cache read / write tokens | 24,764,343 / 761,517 |
| Total tokens | 31,307,039 |
| `cache_hit_rate` (all / coding-workflows / tele-funtoken / binance / fun-token) | 0.800751 / 0.689093 / 0.85526 / 0.846351 / 0.000501 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 101 samples) | 158,000 / 8,110,000 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 17 samples) | 6,031,000 / 7,853,760 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| `claude_*` cost fields | not exported in `analysis_context.json` |

**GH API:** see the GH API Call Audit table. No 429s seen; the lowest `remaining` observed was 4,682 (46830465661).

**Semble / Serena**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 10 / 153,131 (about 15.3 KB per query); coding-workflows 6 / 93,230, tele-funtoken 2 / 31,662, binance 1 / 13,648, fun-token 1 / 14,591 |
| `semble_sources_total` / `semble_static_dup_bytes_total` / `semble_echo_lines_dropped` | 66 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 10 / 0 / 0 / 702,138 (about 70.2 s each) |
| `semble_fallbacks` (contract-test / runtime) | 8 (8 / 0): CI 46811650319 ×4, 46802743922 ×4 |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

**MCP availability per target**

| Target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Reviewer findings:** 4 runs with lines.
- claude-sonnet-5.5 raised 1 (shared 1); gemini-3.1-flash-lite raised 2 (shared 2); glm-5.3-flash raised 2 (shared 2); minimax-m3 raised 0. No lone findings.
- 1 run unavailable: 46802560088, PR 10414 round 3, all four reviewers `reason=consolidator_missing`, which is set in `scripts/review_findings_record.py:689`, although the run succeeded.

**Findings check**

| Status | Count |
|---|---|
| new | 5 (Speed 1 / Cost 1 Semble reuse, Speed 2 heal-pr-reconcile, Reliability 2, Reliability 3, Reliability 4) |
| recurring | 1 (Reliability 5) |
| reopened | 1 (Reliability 1) |
| unverified | 2 (fun-token dependency-audit gate, opBNB credit: workflows not in this checkout) |
| dropped: already fixed on this ref | 3 (Semble contract-test vs runtime fallback split; per-job API counts via `GH_PAT_BUDGET`; reviewer watchdog reason codes at `review_run_reviewers.sh:4621-4664`) |
| dropped: previously decided | 8 (`issue_comment` router / skipped fan-out, D19; runner capacity, plan non-goal; Copilot reviewer, report line 545; CI first-failing-test logging, 2026-10-08; review dispatch pacing, 2026-10-07-2 Speed 1; poller cancellation diagnostics, report line 1284; prompt-prefix and cache experiments, 2026-10-06; poller `SEMBLE_AVAILABLE=false` in lazy mode, 2026-10-07-3 Reliability 4) |

**Data gaps**
- The run-logs folder was not mounted. The cause is in Reliability 1.
- The processing report was readable, but its last processed doc is `workflow-optimization-2026-10-08.md`. The 2026-10-09 to 2026-11-29 reports have no verdicts, so repeated proposals from them (such as the install-claude fix) count as `new`.
- 79 of 179 failures are not listed (Reliability 3). The repos behind `tier1_*`, `memory_maintenance`, `security_dependency_audit` and `opbnb_migration_credit` cannot be confirmed from this checkout.
- Three copilot runs had empty log archives (46820949375, 46821191184, 46821614310).
- `scope.success_sample_rate` is 0.07, so success baselines are sampled.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 4 of 812 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 1.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-sonnet-5.5` | 3 | 1 | 0 | 0 | 0 |
| `google/gemini-3.1-flash-lite` | 3 | 2 | 0 | 0 | 0 |
| `minimax/minimax-m3` | 2 | 0 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 2 | 2 | 0 | 0 | 0 |
