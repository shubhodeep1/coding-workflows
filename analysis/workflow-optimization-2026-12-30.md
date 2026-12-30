<!-- workflow-log-analysis: window_start=2026-12-29T10:42:51Z window_end=2026-12-30T03:43:58Z run=52672767942 -->
## Executive Summary

- **Data gaps (read first).** The collector hit its page limit (`page_limit_reached: true`). `shubhodeep1/tele-funtoken-msg-scoring` and `shubhodeep1/coding-workflows` are **truncated**: only part of their runs are listed. No repository failed. The run-logs directory `/home/runner/work/_temp/workflow-log-output` does not exist in this sandbox, so no `errors/`, `slow/` or `recent/` step log could be opened. Every claim below rests on `analysis_context.json` (run rows, `cost_telemetry`, `ai_memory`, `log_summary`) and on the current code. Confidence: high.
- **S1. The auto-merge checks wait holds a runner for about 45 minutes.** Four `Internal: AI Review & Autofix` runs in `coding-workflows` spent 2,748–2,756 s in the step "Enable auto-merge on PR": 52645668110, 52638550685, 52650477975 and 52648305473. That is about 3.06 runner-hours. The time matches the `AUTO_MERGE_CHECKS_WAIT_MINUTES` default of 45 in `.github/workflows/review_autofix.yml`. When this wait times out, the poll tick already resumes the merge through `_pr_final_ci_merge_pending_mark` in `scripts/pr_checks_lib.sh`. The first step is to make the existing `AUTOFIX_AUTO_MERGE_CHECKS` outcome line visible in the collector. A shorter or adaptive wait should follow once that data exists. Estimated impact: up to about 2,700 runner-seconds per timed-out review run. Confidence: medium.
- **C1. One run is about half the window's Claude spend, and the collector cannot say which step paid.** Run 52656514188 (PR 12537, round 4) cost $34.30 of the $69.46 total Claude spend, across 14 calls. Its "Apply fixes with editor model" step took 3,826 s. The collector only breaks cost down by model. Add a capped `claude_cost_by_step` map. Impact: tells the next window whether reviewer or editor spend dominates. Confidence: high.
- **R1, R2. AI Review runs fail without a clear diagnosis.** Three AI Review runs failed at "Detect merge conflicts" (52658688977, 52522279272, 52516736439). They are labelled `clean_review_no_commit` because the collector does not read `MERGE_DETECT_RESULT`. Two more runs failed in the resolver step after their PR had closed (52663077941, 52670267039; `exit_class=scope`, `rc=1`, root class `pr_closed`). Fix: read the detect line in the collector, and let the resolver step exit cleanly when the PR is already closed. Impact: removes 2 false failures in this window and correctly classifies 3 more. Confidence: medium.
- **R3. Force-tick memory clone fail-opens continue at 4 per run.** Seven implement and validate runs each logged 4 force-tick fail-opens with `clone_failed`. The `clone_detail` key added in PR 12534 is dropped by the collector's allowlist in `_ai_memory_telemetry_payload`, so the cause stays hidden. Impact: shows the cause without a behaviour change. Confidence: high.
- **S2. One implement run spent about 7,966 s outside the model.** Run 52533966956's "Run Codex implementation" step took 8,015 s, but Claude time was only 48.9 s (`claude_duration_ms=48892`). The collector does not read `AI_ENGINE_CAPACITY_WAIT`, so the wait cannot be attributed. Confidence: medium.

## Speed Optimizations

**S1 (critical path and runner pool): make the 45-minute auto-merge wait measurable, then bound it.**
- **Evidence.** In `coding-workflows`, the slowest step of four `review_autofix` runs was "Enable auto-merge on PR": 2,755 s (52645668110), 2,756 s (52638550685), 2,754 s (52650477975) and 2,748 s (52648305473). Twenty more `Internal: AI Review & Autofix` runs took 1,657–3,890 s with no step breakdown (`not_selected`).
  - CI in the same repo has a p50 runner wait of 1,132 s and a p95 of 4,369 s (`runner_wait_by_family.ci`). CI runs themselves take 2,754–5,759 s (for example 52629755014 and 52653895301).
  - So the final CI run usually cannot finish inside a 2,700 s wait. *Inference:* these four waits ended with `outcome=timeout`.
- **Root cause.** In `scripts/pr_checks_lib.sh`, `_pr_wait_for_required_checks` polls for up to `AUTO_MERGE_CHECKS_WAIT_MINUTES`, which defaults to 45 in `review_autofix.yml` env. On timeout it calls `_pr_final_ci_merge_pending_mark`, and the poll tick merges later anyway. The function already logs `AUTOFIX_AUTO_MERGE_CHECKS pr= head_sha= outcome= waited_s= pending= [reason=] ci_check= ci_state=`. `scripts/collect_workflow_logs.py` does not parse that line, so nobody can see how often the 45 minutes are wasted.
- **Exact change, in two steps.**
  1. **Now.** In `scripts/collect_workflow_logs.py`, add a per-run `auto_merge_wait` field from the last `AUTOFIX_AUTO_MERGE_CHECKS` line: `outcome`, `waited_s`, `reason` and `ci_state`, using allowlisted token regexes. This is diagnostic only. Sketch:
     ```python
     AUTO_MERGE_CHECKS_RE = re.compile(
         r"AUTOFIX_AUTO_MERGE_CHECKS pr=(?P<pr>\d+) .*?outcome=(?P<outcome>[a-z_]+) waited_s=(?P<waited>\d+)"
         r"(?: pending=\d+)?(?: reason=(?P<reason>[a-z_]+))?.*?ci_state=(?P<ci_state>[a-z_]+)"
     )
     ```
  2. **Gated by that data.** If most waits end in `timeout` with `ci_state=pending` or `queued`, stop the wait early when the bound CI run is still `queued` and less than about 30% of the budget remains. Then mark pending as the timeout path already does. This keeps the existing merge-resume authorization.
- **Estimated savings.** Up to about 2,700 runner-seconds per timed-out review run: about 11,000 s across the 4 observed runs. Freeing those slots also shortens the CI queue. This is §26 pool relief.
- **Risk.** Step 1 has none. Step 2 is medium, because a run whose CI finishes in the last minutes would merge one poll tick later. It fails safe, because the SHA-bound pending status still exists.
- Finding check: new — evidence: runs 52645668110, 52638550685, 52650477975, 52648305473 (step "Enable auto-merge on PR"). `AUTOFIX_AUTO_MERGE_CHECKS` has no parser in `scripts/collect_workflow_logs.py`. The processing report has no verdict on `AUTO_MERGE_CHECKS_WAIT_MINUTES` or that line (searched).

**S2 (critical path, diagnostic): attribute non-model time inside implement steps.**
- **Evidence.** Run 52533966956 in `tele-funtoken-msg-scoring` (`AI Implement [issue:7247]`) spent 8,015 s in "Run Codex implementation" with `claude_duration_ms=48892`.
  - The comparison runs line up: 52627415017 shows 7,821 s of step time against 7,718 s of Claude time, and 52627724662 shows 5,976 s against 5,883 s.
  - So in 52533966956 about 7,966 s were not model time.
- **Root cause, unknown.** `scripts/ai_engine.sh` emits `AI_ENGINE_CAPACITY_WAIT role= reason=` and `AI_ENGINE_BROKER_OUTAGE_WAIT role= stage= pool_reason=`. The collector parses neither of them, and `engine_attempts` lists only `IMPLEMENT_REPAIR` and `SUMMARISER` successes.
- **Exact change.** In `scripts/collect_workflow_logs.py`:
  - Count `AI_ENGINE_CAPACITY_WAIT` and `AI_ENGINE_BROKER_OUTAGE_WAIT` lines into `engine_attempts.capacity_wait` as `{role:reason: count}`, capped.
  - Add `slowest_step_unattributed_s = slowest_step.seconds - claude_duration_ms/1000`, clamped at 0, for implement and review rows.
- **Estimated savings.** None directly. It decides whether a capacity wait or something else costs about 2.2 h on this run class.
- **Risk.** None; it is collector-only.
- Finding check: new — evidence: run 52533966956. `CAPACITY_WAIT` matches 0 times in `scripts/collect_workflow_logs.py`. No processing-report verdict mentions `AI_ENGINE_CAPACITY_WAIT` (searched).

The pre-push affected-test gate took 2,291–2,759 s in implement runs 52599231248, 52627698257 and 52627761644. This is a micro-observation. The gate is recorded as already-implemented, and step logs were unavailable, so no change is proposed.

## Cost Optimizations

**C1: per-step Claude cost attribution.**
- **Evidence.**
  - The window spent $69.459508 on Claude across 49 calls, and `review_autofix` accounts for $48.09 of it.
  - Run 52656514188 (`Internal: AI Review & Autofix [pr:12537]`, round 4) alone cost $34.298816 over 14 calls and 108 turns. It wrote 3,321,940 cache tokens and read 19,183,526. Its slowest step was "Apply fixes with editor model" at 3,826 s.
  - All 4 reviewers on that round flagged the same 2–3 shared findings, with 0 lone findings (`reviewer_findings`).
- **Root cause.** `scripts/cost_audit.py` and `parse_log` collect `claude_models` per model only. The stream-json `result` event has no role or step, so reviewer spend cannot be told apart from editor spend.
- **Exact change.** In `scripts/collect_workflow_logs.py`, which already walks step logs, sum `claude_cost_usd`, `claude_num_turns` and `claude_duration_ms` per step name into a `claude_cost_by_step` map, keeping the top 5 per run. Pass it through `scripts/analyze_workflow_logs.py`.
- **Estimated savings.** Indirect: it targets the step behind about 49% of this window's Claude spend.
- **Quality risk.** None; it is collector-only.
- Finding check: new — evidence: run 52656514188. `cost_by_step` and `claude_cost_by` have no matches in `scripts/`. No verdict on per-step or per-role cost appears in the processing report.

**Semble and Serena, observations only (no change).**
- **Semble:** 8 queries returned 217,887 bytes from 53 sources, with `static_dup_bytes=0` and no echo drops, so Semble is adding no duplicate context.
  - Bootstraps took 514,547 ms in total, about 64 s each.
  - Bootstrap and index caching were decided earlier, so no change is proposed here.
- **Serena:** no queries ran. Its 2 fallbacks are `disabled` (run 52629494853), which is configured fail-open behaviour.

## Reliability Improvements

**R1: classify "Detect merge conflicts" failures from `MERGE_DETECT_RESULT`.**
- **Failure evidence.** Three AI Review runs failed in "Detect merge conflicts":
  - 52658688977 (`tele-funtoken-msg-scoring`, PR 7264, step 1 s)
  - 52522279272 (`fun-token-multi-chain`, PR 1200, step 0 s)
  - 52516736439 (`fun-token-multi-chain`, logs not selected)

  The collector labels the first two `root_failure_class=clean_review_no_commit`, and their reviewers show `consolidator_missing`. Both labels describe effects, not the step that failed.
- **Root cause category.** Observability gap. The ERR trap in `scripts/review_autofix_step_detect_merge_conflicts.sh` prints `MERGE_DETECT_RESULT outcome=error rc= line=` (applied in 2026-12-28-2). `scripts/collect_workflow_logs.py` never reads it.
- **Exact fix.** Parse the last `MERGE_DETECT_RESULT` line into `merge_detect_result` with `rc` and `line`. When the failing step is "Detect merge conflicts" and no stronger class applies, use `root_failure_class=merge_detect_error` as a fallback, the same way the `implement_preflight_<reason>` fallback works.
- **Expected impact.** Three failures in this window get a precise class and line number, so the next window can fix the failing command.
- **Rollback.** Collector-only, and an additive field.
- Finding check: recurring — evidence: runs 52658688977, 52522279272, 52516736439 still fail at this step. The prior verdict for the `MERGE_DETECT_RESULT` ERR trap is "applied" (report line 2583), but the line is not ingested: `MERGE_DETECT_RESULT` has 0 matches in `scripts/collect_workflow_logs.py`.

**R2: the resolver step should exit cleanly when the PR is already closed.**
- **Failure evidence.** Two `tele-funtoken-msg-scoring` runs concluded `failure`, both with `prov_reason=none`:
  - 52663077941, PR 7264: "Run Codex resolver, validate, stage, commit" took 128 s; `resolver_terminal` shows `exit_class=scope`, `attempts=0`, `rc=1`.
  - 52670267039, PR 7272: the same step took 120 s, with the same `scope` and `rc=1` result.

  Both have `root_failure_class=pr_closed`, which `finalize_reason` reads from `REVIEW_AUTOFIX_RUN_SUMMARY_V1`.
- **Root cause category.** Race: the PR closed during the run. PR 12522 (issue 12509) added the `REVIEW_HEAD_CHECKOUT stage=pr_closed outcome=skipped_closed` clean exit, but only in `scripts/review_autofix_step_checkout_pr_head_branch.sh`. A PR that closes after checkout still reaches the resolver. The resolver then fails closed, and the run is marked failed.
- **Exact fix.** On the non-zero exit path of the resolver step:
  1. Do one PR-state read with `gh_retry`. That is one call, and only on failure.
  2. If the state is `CLOSED` or `MERGED`, print `REVIEW_CONFLICT_RESOLVE outcome=skipped_closed pr=<n>`, set `PR_CLOSED=true` in `GITHUB_ENV`, and exit 0.
  3. If the PR is open or the read fails, keep the current `rc=1`.
- **Expected impact.** Removes 2 of the 5 `review_autofix` failures in this window (`failure_count=5`), plus the heal and triage noise they trigger.
- **Rollback.** An open PR behaves exactly as before, and an unreadable state fails closed.
- Finding check: recurring — evidence: runs 52663077941 and 52670267039, created 2026-12-30. The prior verdict "R2 / S2 closed-PR clean exit" is applied (PR 12522, report line 2640), but it covers only the checkout step. *Inference:* the consumer pin `f0c2a32c` may predate PR 12522; the run logs could not be read to confirm.

**R3: show `clone_detail` for force-tick fail-opens.**
- **Failure evidence.** Seven runs each have `ai_memory.fail_open=4` (`force-tick-get` 2, `force-tick-put` 2) with `fail_open_stderr_categories={clone_failed: 4}`: 52629494853, 52533966956, 52627415017, 52627724662, 52642671841, 52599231248 and 52664664895. That is 28 fail-opens across `implement` and `validate`.
- **Root cause category.** Observability gap. `scripts/memory_helpers.sh` writes `"clone_detail":"<category>"` into the force-tick telemetry (line 1110). The allowlist in `_ai_memory_telemetry_payload` (`scripts/collect_workflow_logs.py`, around lines 3782–3840) keeps `stderr_category` but drops `clone_detail`.
- **Exact fix.** Copy `clone_detail` when it matches `AI_MEMORY_TELEMETRY_TOKEN_RE`. Aggregate it into a capped `fail_open_clone_details` map next to `fail_open_stderr_categories`, and add that map to `AI_MEMORY_SUMMARY_MAP_KEYS`.
- **Expected impact.** The next window shows the clone cause, for example auth, network, missing ref or timeout, for 4 fail-opens per pipeline run.
- **Fail-open.** Unchanged; the change is collector-only.
- Finding check: recurring — evidence: the 7 runs above. The prior verdict for R2 (force-tick `clone_detail`, PR 12534) is applied (report line 2622), but the collector does not keep the key: `clone_detail` has 0 matches in `scripts/collect_workflow_logs.py`.

**Quantified signals with no new action.**
- `BREAK_GLASS` = 0 and `CONTEXT_BUDGET_WARN` = 0 in every family, so there is no sign of rubric or prompt-size pressure.
- `SEMBLE_FALLBACK`: all 20 are `reason=contract-test` in the `ci` family. Runtime fallbacks, bootstrap failures and unused bootstraps are all 0, which is healthy.
- `SERENA_FALLBACK`: 2, both `disabled` (run 52629494853), which is configured behaviour.
- `SERENA_PROBE` ok, failed and skipped are all 0.
- `Security Dependency Audit` in `fun-token-multi-chain` failed in 16 of 26 runs (61.5%), always at "Dependency Audit Gate (solana)". This was dropped as previously decided.

## AI Memory Health

These figures come from the `ai_memory` blocks on deep-dive rows, 14 distinct runs. The `AI_MEMORY_TELEMETRY` lines themselves could not be read.

- **Retrieves.** There were 11 retrieves and 7 returned records, a 63.6% hit rate.
  - Retrieved tokens sum to 7,994, about 727 per retrieve. The budget value is not present in the summaries.
  - Every zero-record retrieve was a `review_autofix` run with `keyword_method=llm` and 195–276 tokens: 52658688977, 52522279272, 52663077941 and 52670267039.
  - Implement retrieves with `plain` keywords hit 4 of 4.
- **Keyword method.** `llm` 6, `plain` 5, `none` 0.
- **Latency.** `retrieve_duration_ms_max` reached 38,570 (52627415017) and `retrieve_select_duration_ms_max` reached 3,802 (52645668110). The clone itself dominates.
  - The read-clone timeout from PR 12518 bounds the tail. No run came near 120 s.
- **Fail-open.** 28 events, all force-tick `clone_failed`; see R3. `enabled:false` count: 0. `unavailable`: 0.
- **Push retries.** The maximum was 7, in 52663077941 (`non_fast_forward` 8), followed by 6 in 52656514188.
  - Push contention was decided earlier, so no new recommendation is made.
- No recommendation in this section beyond R3.

## GH API Call Audit

These figures come from `GH_PAT_BUDGET` and `GH_PAT_STEP_CALLS` in the log summaries.

| Repo / run | calls_in_job | remaining | Hot spot |
|---|---|---|---|
| tele-funtoken poller 52671745397 | 104 | 4,973 | `process_tracking:86` |
| coding-workflows sweep 52671630036 | 38 | 3,620 | `sweep_enumerate:18` |
| mongo-explorer poller 52672275725 | 37 | 4,975 | `standalone_stall_recovery:16` |
| fun-token poller 52671923209 | 30 | 3,551 | `process_tracking:12` |
| binance / fbc / bitsafe pollers | 27 each | 3,561–3,617 | `unblock_scan:6` |
| multi-user poller 52671945548 | 25 | 3,535 | `unblock_scan:6` |

- The logs show no HTTP 429, no secondary rate limit, and no retry storm. The lowest remaining budget, 3,535, sits above both `POLL_OPTIONAL_PAT_FLOOR` (1,500) and `POLL_RELEASE_GATE_PAT_RESERVE` (1,000).
- `process_tracking` (86 of 104 calls) was decided at O2 and was dropped.
- `standalone_stall_recovery:16` was seen once. There is not enough evidence for a batching change, and the budget is healthy.
- S1's wait does not add API load: the wait already routes reads through `gh_read` and backs off to `AUTO_MERGE_CHECKS_POLL_MAX_SECONDS` (180).
- R2 adds at most one PR-state read, and only on the failure path.
- No new batching recommendation this window.

## Prompt Cache & Memory System

- **Cache hit rates.**
  - The OpenRouter `cache_hit_rate` was 0.75266 with coverage 1.0 over 16 calls. Claude's `claude_cache_hit_rate` was 0.891379.
  - The weakest run was 52645668110: Claude 0.646943, with 581,692 cache-write tokens against 1,065,949 read, across 4 panel reviewers.
  - The weakest OpenRouter run was 52658688977 at 0.608828, with 406,113 written and 1,562,327 read.
  - Implement runs hold at 0.954 (`implement` family), and plan at 0.932.
- **Fragmentation.** The low panel hit rates line up with first-round reviews: round 1 on PR 12562 and round 0 on PR 7264. *Inference:* the cache is being written per reviewer slot on a new head. Prompt-cache layout was decided earlier, and C1 will show which steps pay the cache writes.
- **`CONTEXT_BUDGET_WARN`** = 0, so prompt growth is not eroding cache value.
- **Memory retrieval** is covered under AI Memory Health.
- No new recommendation here; this section relies on C1.

## Orchestrator Health

- **Validate loop.** `AI Validate [tracking:7234]` failed in cycle 1 with `needs_fixes` (52629494853, `fix_issues=1`, `self_heal_attempt 0/2`). Later validate runs succeeded (52642671841 at 4,508 s and 52664664895 at 3,383 s). The loop is progressing; it is not stuck.
- **Clarify and plan.** 166 of 201 clarify runs and 130 of 162 plan runs ended `skipped` or other. Skipped-run fan-out was decided earlier.
  - The phase gates behaved correctly. Run 52672577605 shows `AI_PHASE_GATE_V1 ... reason=issue_closed outcome=skip issue=12570`.
  - Run 52671471978 skipped signed auto-approval with `PLAN_AUTO_APPROVAL outcome=skip reason=credentials_unset missing=AI_PIPELINE_APPROVAL_SECRET` (`tele-funtoken-msg-scoring`). This is a consumer configuration choice.
- **Poller.** Run 52526120600 failed in "Fetch branch history without the memory branch" after 912 s. This was dropped as already fixed: issue #12514 set per-attempt limits in `.github/workflows/orchestrate_poll.yml`.
- **Zombie runs.** Runs 47900176961 and 47900652161 are still logged as `AUTOFIX_SWEEP_STALE_QUEUED` at about 32,170 minutes old, and as `ZOMBIE_RUN_IGNORED`. The guard already handles them, so this was dropped as already fixed.
- **Merge controller.** Shadow mode recorded `pr=11876 decision=wait reason=final_ci_running` (52671513849), which matches the S1 pattern: CI still running at review end.
- **Indicators to track:**
  - `auto_merge_wait.outcome` distribution (S1)
  - `merge_detect_result` count (R1)
  - `REVIEW_CONFLICT_RESOLVE outcome=skipped_closed` count (R2)
  - `fail_open_clone_details` (R3)
  - `AUTOFIX_SWEEP_END dispatched/skipped_active`

## Pipeline Flow Bottlenecks

| Stage | Queueing | Compute | Retry / merge overhead |
|---|---|---|---|
| CI (coding-workflows) | p50 runner wait 1,132 s, p95 4,369 s; 1,511 jobs over 33 runs | p50 504.5 s, p95 4,092 s per run; 1,333,167 slot-seconds | 21 cancelled |
| review_autofix | p50 wait 86 s, p95 231 s | p95 2,826 s | **auto-merge wait about 2,750 s (S1)**; 2 closed-PR failures (R2) |
| implement | p50 wait 27 s | model up to 7,718 s (52627415017); pre-push gate up to 2,759 s | 7,966 s unattributed (S2) |
| validate | p50 wait 1 s | 2,681–4,322 s "Run validation process" | 1 `needs_fixes` cycle |
| clarify / plan | 59–330 s hosted-runner queue in log summaries (52672337574, 52672509452) | about 1–6.5 min | — |

Fixes in order of end-to-end impact:
1. **S1.** The review job holds a slot for about 45 minutes while CI is itself queued, which adds to the same pool contention.
2. **R2 and R1.** These remove false failures and the heal work that follows them.
3. **S2 and C1.** These provide attribution for the implement-time and cost outliers.

CI queue and re-sharding were dropped as previously decided.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows (truncated)
- **Bottlenecks:** the CI runner queue (p50 1,132 s) and the review auto-merge wait (about 2,750 s in 4 runs).
- **Failures:** 2 CI failures, both PR-specific test failures:
  - 52648993930: `tests/test_review_autofix_review_pipeline_contract.py`
  - 52659785091: "Workflow failure heal contract and driver tests (moved part 3)"
- **Cost:** $43.56 of Claude spend, including $34.30 for run 52656514188.
- **Actions:**
  1. S1: ingest `AUTOFIX_AUTO_MERGE_CHECKS`, then bound the wait.
     - Finding check: new — evidence: runs 52645668110, 52638550685, 52650477975, 52648305473. No parser and no prior verdict.
  2. C1: `claude_cost_by_step`.
     - Finding check: new — evidence: run 52656514188. No per-step cost field and no prior verdict.
  3. R3: `fail_open_clone_details`.
     - Finding check: recurring — evidence: runs 52627415017 and 52627724662 (4 `clone_failed` each). PR 12534 is applied, but the key is dropped by the collector.

### shubhodeep1/tele-funtoken-msg-scoring (truncated)
- **Bottlenecks:** validate (2,681–4,322 s) and the implement outlier 52533966956 (8,015 s).
- **Failures:** 5. These are closed-PR resolver failures (52663077941, 52670267039), the detect-merge failure 52658688977, validate `needs_fixes` (52629494853), and a poller fetch hang (52526120600, already fixed).
- **Cost:** $19.06 of Claude spend.
- **Actions:**
  1. R2: clean exit on a closed PR in the resolver step.
     - Finding check: recurring — evidence: runs 52663077941 and 52670267039. Prior verdict applied (PR 12522), covering checkout only.
  2. R1: `merge_detect_result` ingestion.
     - Finding check: recurring — evidence: run 52658688977. The ERR trap is applied (report line 2583) but not ingested.
  3. S2: capacity-wait and unattributed-time fields.
     - Finding check: new — evidence: run 52533966956 (8,015 s step, 48.9 s of Claude time). No parser and no prior verdict.

### shubhodeep1/fun-token-multi-chain
- **Bottlenecks:** "Verifiable build of the OFT program" (632 s, 52504790802).
- **Failures:**
  - 16 Security Dependency Audit failures, in the consumer's solana audit gate (dropped as previously decided).
  - 2 AI Review failures at "Detect merge conflicts".
  - 1 `AI Implement [issue:1205]` that ended `blocked` (52619044846).
- **Cost:** $6.83 of Claude spend.
- **Actions:**
  1. R1: classify the detect failures.
     - Finding check: recurring — evidence: runs 52522279272 and 52516736439. The ERR trap is applied but not ingested.
  2. R3: clone detail. This repo needs no specific evidence because it applies through the shared collector.
     - Finding check: recurring — evidence: shared collector gap (`clone_detail` dropped). Prior verdict applied, PR 12534.
  3. S1: applies through the reusable review workflow.
     - Finding check: new — evidence: same code path (`AUTO_MERGE_CHECKS_WAIT_MINUTES=45`). No fun-token run in this window showed the wait, so impact here is unmeasured.

### shubhodeep1/binance-blessings, shubhodeep1/bitsafe.io, shubhodeep1/fbc_shutdown, shubhodeep1/mongo-explorer, shubhodeep1/multi-user-ai-agent
- These repos had 0 failures across 100–121 runs each, with p95 durations of 227–305 s and no AI spend in sampled logs.
- The only bottleneck is hosted-runner queueing; for example, cancel-on-close run 52671492681 in mongo-explorer waited 103 s.
- **Action:** none specific to these repos. S1 and R3 reach them through the shared reusable workflows and collector.
  - Finding check: new — evidence: shared code paths only. No run in these repos shows the problem in this window.

## Metrics Appendix

**Runs**

| Repo | Total | Success | Failure | Cancelled | Failure rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|
| coding-workflows | 999 | 422 | 2 | 65 | 0.20% | 11 | 2,754 |
| tele-funtoken-msg-scoring | 1,000 | 414 | 5 | 5 | 0.50% | 8 | 861 |
| fun-token-multi-chain | 809 | 358 | 23 | 0 | 2.84% | 10 | 682 |
| binance-blessings | 121 | 111 | 0 | 0 | 0% | 175 | 303 |
| bitsafe.io | 101 | 101 | 0 | 0 | 0% | 176 | 285 |
| fbc_shutdown | 101 | 101 | 0 | 0 | 0% | 146 | 227 |
| mongo-explorer | 100 | 100 | 0 | 0 | 0% | 147 | 292 |
| multi-user-ai-agent | 101 | 101 | 0 | 0 | 0% | 170 | 305 |
| **All** | 3,332 | 1,708 | 30 | 70 | 0.90% | 18 | 1,115 |

**Tokens, cache and timing**

| Metric | Value |
|---|---|
| Claude calls / turns | 49 / 480 |
| Claude tokens: input / output / cache write / cache read | 748 / 340,418 / 6,582,876 / 54,027,607 |
| Claude cost | $69.459508 |
| OpenRouter calls / prompt / completion / total | 16 / 1,452,996 / 109,123 / 11,807,096 |
| OpenRouter cache write / read | 1,440,432 / 8,804,733 |
| `cache_hit_rate` (coverage) | 0.75266 (1.0) |
| `claude_cache_hit_rate` | 0.891379 |
| Codex calls | 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 11,000 / 8,731,430 (134 samples) |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |

**Semble, Serena and MCP**

| Metric | Value |
|---|---|
| Semble queries / bytes / sources / static_dup_bytes | 8 / 217,887 / 53 / 0 |
| Semble bootstraps / failed / unused / total ms | 8 / 0 / 0 / 514,547 |
| Semble fallbacks (contract-test / runtime / excluding disabled) | 20 (20 / 0 / 0) |
| Serena queries / response bytes / tool calls | 0 / 0 / 0 |
| Serena fallbacks | 2 (`disabled` 2) |
| MCP availability, Serena: probe_ok / probe_failed / probe_skipped | 0 / 0 / 0 |
| Other MCP servers observed | none |

**GH API (poll and sweep)**

| Metric | Value |
|---|---|
| calls_in_job range | 25–104 |
| Lowest remaining | 3,535 |
| 429 / secondary rate limits | 0 / 0 |

**Findings check**

| Status | Count |
|---|---|
| new | 3 (S1, S2, C1) |
| recurring | 3 (R1, R2, R3) |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 3 (poller fetch hang #12514; zombie queued-run guard; `consolidator_missing` detail already printed as `warnings=`) |
| dropped: previously decided | 7 (fun-token dependency audit gate; CI runner queue and re-sharding; Semble bootstrap and index cache; memory push contention; poller `process_tracking` calls; skipped-run fan-out; prompt-cache layout) |

**Data gaps**
- `/home/runner/work/_temp/workflow-log-output` is absent, so no step logs, `summary.json`, `errors/`, `slow/` or `recent/` could be read.
- `coding-workflows` and `tele-funtoken-msg-scoring` are truncated (`page_limit_reached`).
- `success_sample_rate` is 0.07, and several log summaries note truncation of about 100k–738k characters.
- The memory retrieve token budget is not present in the summaries.
- `analysis/recommendation-processing-report.md` was readable and was used for the findings check.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 4 of 320 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 2.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 2 | 3 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 2 | 4 | 1 | 1 | 0 |
| `openai/gpt-6-luna` | 2 | 5 | 2 | 2 | 0 |
| `z-ai/glm-5.3-flash` | 2 | 2 | 0 | 0 | 0 |

## Deep Audit — Workflows & Scripts (2026-12-30)

### Section 1: Bug & Correctness Sweep

**Scope and data gaps.** This pass went deep on `scripts/gh_helpers.sh` (the retry helpers), `.github/workflows/implement.yml`, `.github/workflows/plan.yml`, the "Resolve integration ref" blocks in five workflows, `scripts/unblock_judge.sh`, `scripts/review_rb_judge.sh`, `scripts/plan_split_dispatch.sh`, `scripts/tg_helpers.sh`, `scripts/workflow_failure_heal_intake.sh` and the scheduled workflows.
- **`scripts/orchestrate_poll_process.sh` exists but was not audited in this pass.** It is referenced by `.github/workflows/orchestrate_poll.yml:1551-1555`, `tests/test_orchestrate_poll_process.py:26` and CLAUDE.md §15. Its loops and its batch helpers (`_fetch_candidate_issue_details_graphql`, `_fetch_linked_pr_status_graphql`) were not reviewed, so the bug, batching, dead-call and TODO/FIXME results in this report do not cover that file.
- No shell was available, so the byte and character counts in Section 4 are estimates.
- None of these findings repeats an item in the report's existing sections, which cover collector and telemetry changes S1, S2, C1, R1, R2 and R3.

**BUG-001**
- **Location:** `.github/workflows/implement.yml:4257-4298`, step "Handle no-op implementation".
- **Severity:** Medium. **Category:** `bug`.
- **Description:** In the fall-through path, the step posts the comment, then sets labels, all under `set -euo pipefail` (line 4044).
  - The comment post `gh_retry gh api "repos/${{ github.repository }}/issues/${ISSUE_NUMBER}/comments" -f body="${noop_body}"` (lines 4281-4282) has no `|| …` guard.
  - `gh api … -f` is a POST, so `gh_retry` makes a single attempt (`_gh_cmd_is_unsafe_post`, `scripts/gh_helpers.sh:3207-3219`, enforced at 3750-3752).
  - One transient 5xx therefore ends the step before `ensure_label_exists` and the `--add-label 'ai:implementation-failed'` edits (lines 4287-4298) run. The issue is left without the failure label the orchestrator re-issues from (the comment at 4277 says "Labeling `ai:implementation-failed` for orchestrator re-processing").
  - The sibling guards in the same step already tolerate this failure: Guard 0 at 4090-4094, and Guard 2 at 4250-4253.
- **Recommended fix:** Apply the labels first, then post the comment best-effort:
  ```bash
  if ! gh_retry gh api "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" -f body="${noop_body}" >/dev/null; then
  	echo "::warning::Could not post the no-op comment on #${ISSUE_NUMBER}; the ai:implementation-failed label is still applied."
  fi
  ```
  Use `${REPO}` in place of `${{ github.repository }}`, and change line 4050 itself from `REPO="${{ github.repository }}"` to `REPO="${GITHUB_REPOSITORY}"` (see EXPR-003).

**BUG-002**
- **Location:** `.github/workflows/implement.yml:4042`, `4209-4227`.
- **Severity:** Low. **Category:** `bug`.
- **Description:** `IMPL_NOOP_ANCESTRY_THRESHOLD` comes from `vars` (line 4042). The only validation is `[[ "${threshold}" =~ ^[1-9][0-9]*$ ]]` (line 4211), which has no upper bound. `for hop in $(seq 1 "${threshold}")` makes 2 REST calls per hop (lines 4215 and 4219-4220). A mis-set variable such as `500` allows up to 1,000 calls per no-op run against the shared PAT budget. The comment at 4205 assumes "up to 2 * threshold calls".
- **Recommended fix:** Clamp the value, for example `[ "${threshold}" -le 10 ] || threshold=10`, and log `IMPL_NOOP_ANCESTRY_THRESHOLD clamped=10` when the clamp applies.

**BUG-003**
- **Location:** `.github/workflows/implement.yml:5268-5282`, step "Collect PR metadata and changed files".
- **Severity:** Low. **Category:** `bug`.
- **Description:**
  - `gh pr view … --json headRefName,files` (line 5270) returns at most the first 100 files, because gh's `files` field is a single GraphQL page [NEEDS VERIFICATION against the installed gh version].
  - On a PR with more than 100 files, `CHANGED_FILES_FILE` is non-empty but truncated. The `git show` fallback (5277-5281) only runs when the file is empty, so `PR_METADATA_FILE.changed_files` is silently incomplete.
  - The call is also a raw `gh` call with no retry. A transient failure falls back to `{}`, and then `jq '.files[].path'` errors out (it is masked by `|| true`).
- **Recommended fix:**
  - Read the files through the paginated REST pattern already used in `scripts/gh_helpers.sh:2041`: `gh_retry gh api --paginate "repos/${REPO}/pulls/${PR_NUMBER}/files?per_page=100" --jq '.[].filename'`.
  - Keep `headRefName` from a `gh_retry`-wrapped `gh pr view --json headRefName`.
  - Alternatively, keep the current call and also run the git fallback when exactly 100 paths come back.

**SEC-001**
- **Locations:** 31 `git -c http.extraHeader=…` occurrences on argv in 8 workflow files (`grep -n 'http.extraHeader' .github/workflows/*.yml`; the 32nd match, `security-audit.yml:394`, already uses the `GIT_CONFIG_*` env form):
  - Resolver sites (`resolver_git_auth_header`): `.github/workflows/plan.yml:237`, `.github/workflows/clarify.yml:159`, `.github/workflows/implement.yml:846`, `.github/workflows/validate.yml:273` and `542`, `.github/workflows/orchestrate_clarify_respond.yml:302`.
  - gh_helpers bootstrap sites (`ghr_auth`, 4 occurrences each): `.github/workflows/implement.yml:228-236`, `.github/workflows/validate.yml:189-197`, `.github/workflows/orchestrate_clarify_respond.yml:137-145`, `.github/workflows/security-audit.yml:151-159`, `.github/workflows/issue_pr_status.yml:1488-1496`, `.github/workflows/review_autofix.yml:462-470`.
  - Activation-verify support checkout (`unv_auth`): `.github/workflows/issue_pr_status.yml:1756`.
- **Severity:** Medium. **Category:** `security`.
- **Description:**
  - Each site builds `printf 'x-access-token:%s' "${GH_TOKEN}" | base64` (the GH_PAT) and passes it to git **on argv**, for example `git -c "http.extraHeader=Authorization: Basic ${resolver_git_auth_header}" "$@"` (resolver) or `git -c http.extraHeader="${ghr_auth}" …` (bootstrap).
  - Problem 1: argv is readable by every process on the runner through `/proc/<pid>/cmdline`, including tools the job launches afterwards.
  - Problem 2: the base64 form is never registered with `::add-mask::`. Grep finds no `add-mask` in `plan.yml` and none for any `base64` header in `scripts/` or the workflows. Any git trace (`GIT_TRACE`, `GIT_CURL_VERBOSE`) or error echo of the header would print the token unmasked. The clone-log scrubber `sed -E 's#x-access-token:[^@]+@#…#'` (for example `plan.yml:264,277,287`) only matches the URL-embedded form, not the header form.
  - The repo's own convention is env-only: `scripts/pr_checks_lib.sh:5108-5125` and `scripts/review_merge_train.sh:807-825` say "through GIT_CONFIG_* variables … never argv", and `scripts/alert_self_fix.sh:141-155` follows it.
- **Recommended fix:**
  - At each site, emit `echo "::add-mask::<base64 value>"` right after computing it (`resolver_git_auth_header`, or the base64 part of `ghr_auth` / `unv_auth`).
  - Replace the `git -c` wrapper with the `GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="http.https://github.com/.extraheader" GIT_CONFIG_VALUE_0="AUTHORIZATION: basic …" git "$@"` form, exactly as in `_asf_git_auth`.
  - See DUP-004 for a shared helper.

**SEC-002**
- **Location:** `.github/workflows/implement.yml:4209-4227`, plus the marker source at `4261-4282`.
- **Severity:** Low. **Category:** `security`.
- **Description:**
  - Guard 2 closes the current issue with `ai:closed` once `ancestor_noop_count >= threshold`.
  - It counts an ancestor as a no-op when **any** comment on it matches `test("produced no repository changes"; "i")` (lines 4219-4220). Comment author is not filtered, and there is no machine marker; the fall-through body at 4261 has no HTML marker.
  - Any user who can comment on the ancestor issues can plant that phrase and force an early `ai:closed` on a later re-issue. *Inference:* the chain only follows `Re-issued from #N` lines in automation-written bodies, so exploiting it takes comments on `threshold` consecutive ancestors.
  - `plan.yml:413-436` shows the safer pattern: count markers only on comments whose `user.login` equals the GH_PAT login.
- **Recommended fix:**
  - Append `<!-- ai:implement-noop:v1 issue=${ISSUE_NUMBER} -->` to `noop_body`.
  - In the jq filter, require `.user.login == $login` (resolved once with `gh api user --jq .login`, as at `plan.yml:395`) and the marker, instead of the free-text phrase.
  - Keep the phrase match for one release for older comments, also limited to that login.

**SHELL-001**
- **Locations:** `.github/workflows/plan.yml:1861-1864` (`for cid in ${CLARIFY_IDS}`) and `.github/workflows/test-and-mark-stable.yml:3356` (`for JOB_ID in ${CAP_JOB_IDS}`).
- **Severity:** Low. **Category:** `shellcheck`.
- **Description:** Both loops expand unquoted variables (SC2086) and rely on jq emitting only numeric IDs. The second loop re-validates with `[[ … =~ ^[0-9]+$ ]]`; the first does not. This is safe today but fragile: a jq filter change that emits a non-ID string would be word-split and glob-expanded.
- **Recommended fix:** Use `mapfile -t clarify_ids < <(jq -r … "${ISSUE_COMMENTS_FILE}")`, then `for cid in "${clarify_ids[@]}"; do [[ "${cid}" =~ ^[0-9]+$ ]] || continue; …`.

### Section 2: GitHub API Call Redundancy Audit

The report's "GH API Call Audit" section found no 429s or retry storms in this window. The items below are structural candidates.

**API-001**
- **Location:** `scripts/gh_helpers.sh:4017-4091` (`gh_api_json_to_file`).
- **Severity:** Medium. **Category:** `api-redundancy`, a retry on non-transient errors.
- **Description:**
  - `gh_retry` (3815-3822) and `gh_retry_to_file` (3930-3938) call `_is_gh_permanent_failure` before retrying. The comment at 2479-2481 documents that order.
  - `gh_api_json_to_file` does not. On a 404, 401 or 422 it retries `GH_RETRY_MAX_ATTEMPTS` times (default 5) with 1+2+4+8 = 15 s of sleeps (lines 4070-4077).
  - Callers that expect a 404 pay for it:
    - `scripts/workflow_failure_heal_intake.sh:1029` reads `issues/N` and treats a deleted issue as `issue_not_found`.
    - `scripts/workflow_failure_heal_intake.sh:1049` reads `pulls/N`.
    - Also lines 2508 and 2539.
  - Callers already work around the gap with `GH_RETRY_MAX_ATTEMPTS=1` (4566, 4573, 4670, 5298, 5310, 5336, 5891) or bypass the helper entirely (comment at 3370-3375).
- **Call count:** 5 calls and 15 s per permanent failure now; 1 call and 0 s after the fix.
- **Recommended fix:** In the non-zero-exit branch (`gh_helpers.sh:4058-4061`), add the same short-circuit as `gh_retry_to_file`, ahead of the rate-limit check:
  ```bash
  if _is_gh_permanent_failure "${stderr_content}"; then
  	echo "::warning::gh command failed with non-retryable error (attempt ${attempt}/${max_attempts}); not retrying: $(_gh_cmd_log_summary "$@")" >&2
  	rm -f "${stderr_file}"
  	: > "${outfile}"
  	return 1
  fi
  ```
  The `GH_RETRY_MAX_ATTEMPTS=1` workarounds can then be removed in a later pass.

**API-002**
- **Location:** `.github/workflows/implement.yml:4214-4227`.
- **Severity:** Low. **Category:** `api-batching`.
- **Description:** Each hop of the ancestor walk issues two REST calls: `issues/${current}` for the body (4215) and a paginated `issues/${parent_num}/comments` (4219-4220). The walk is sequential, because the next parent number comes from the body, so aliasing across hops is not possible. Within a hop, both reads fit in one GraphQL query.
- **Call count:** 2 × threshold now (4 at the default of 2, more with paginated comments); 1 × threshold after the fix.
- **Recommended fix:** One query per hop: `repository(owner:,name:){ issue(number:$n){ body comments(last:100){ nodes{ author{login} body } } } }`. Follow the batching-contract docstring convention of `_fetch_candidate_issue_details_graphql` (CLAUDE.md §15). Combine with SEC-002's author filter, and fail open to the existing REST path when the query errors.

**API-003**
- **Location:** `scripts/unblock_judge.sh:3677-3702`.
- **Severity:** Low. **Category:** `api-batching`.
- **Description:**
  - Up to 10 fix-up issues (`.[:10]`, line 3683) are read one at a time with raw `gh api "repos/${REPOSITORY}/issues/${fixup}"` inside a `for` loop (3686-3689).
  - The reads bypass `gh_retry`. Elsewhere in the same file, the run read at 6731 uses `gh_retry`. A single transient 5xx therefore returns `read_failed` (return 2) for the whole cancel path.
- **Call count:** up to 10 now; 1 aliased GraphQL query after the fix.
- **Recommended fix:**
  - Build `i0: issue(number:N0){number state stateReason title body author{login} labels(first:50){nodes{name}}} …`, plus `repository{issue(…)}` aliases, in one `gh_retry gh api graphql` call.
  - Map the result to the REST shape `unblock_actions.py cancel-fixups` reads (`user.login`, `labels[].name`, `state`) [NEEDS VERIFICATION of the fields that helper consumes].
  - Treat a `null` alias as the current 404 `continue`. Fall back to the REST loop, wrapped in `gh_retry`, when the GraphQL call fails.

**API-004**
- **Location:** `scripts/plan_split_dispatch.sh:122-135`.
- **Severity:** Low. **Category:** `api-redundancy`.
- **Description:** The script makes up to 2 `actions/workflows/<file>` reads (125-126) to find the wrapper, then 1 `repos/${REPO}` read for `default_branch` (134). In consumer repos the first candidate, `internal-orchestrate.yml`, is always a 404.
- **Call count:** 3 now; 1 after the fix, or 0 for the default branch when it is passed in.
- **Recommended fix:**
  - Read `repos/${REPO}/actions/workflows?per_page=100` once and pick `.workflows[] | select(.path | endswith("/internal-orchestrate.yml") or endswith("/ai-orchestrate.yml"))` together with its `.state`.
  - Take the default branch from the caller's `github.event.repository.default_branch` through `env:` [NEEDS VERIFICATION that the plan.yml caller can export it]. Keep the REST read as the fail-open fallback.

**API-005**
- **Location:** `scripts/review_rb_judge.sh:1348-1353` and `1382-1387` (`_resilient_phase_swap`).
- **Severity:** Low. **Category:** `api-redundancy`.
- **Description:** One `DELETE …/labels/<name>` per stale phase label, inside `while read` loops. N is small, typically 1–3 phase labels. The comment at 1369-1372 says a full-label PUT is deliberately avoided for race safety.
- **Call count:** N DELETEs now; 1 after the fix.
- **Recommended fix:** Pass every stale label to one `gh_retry gh issue edit "${_rps_issue}" --repo "${REPOSITORY}" --remove-label a --remove-label b`. That is a single `removeLabelsFromLabelable` mutation, still targeted and never a PUT. Keep the per-label loop as the fallback when the edit fails, so the per-label warnings survive [NEEDS VERIFICATION that gh does not fail the whole edit when one label is already gone].

**BATCH-001**
- **Location:** `scripts/review_autofix_step_deterministic_skip_merge.sh:433-442`.
- **Severity:** Low. **Category:** `api-batching`.
- **Description:** One `POST issues/<n>/labels` per linked closing issue in a `while read` loop. A PR usually links one issue, so the saving is small.
- **Call count:** N now; 2 after the fix (one label-id lookup plus one aliased `addLabelsToLabelable` mutation) when N is 3 or more.
- **Recommended fix:** Only worth doing when N ≥ 3. Otherwise document the loop as bounded with a §15 audit comment above it.

### Section 3: Code Duplication & Modularization Opportunities

**DUP-001**
- **Locations:**
  - "Resolve integration ref" blocks: `.github/workflows/clarify.yml:115-369`, `.github/workflows/plan.yml:192-510`, `.github/workflows/implement.yml:801-982`, `.github/workflows/validate.yml:208-372`, `.github/workflows/orchestrate_clarify_respond.yml:260-394`.
  - The `label_missing` hold Python is copied in `clarify.yml:301` and `plan.yml:417`.
- **Severity:** Medium. **Category:** `duplication`.
- **Description:**
  - The same resolver bootstrap appears five times. Each copy defines `resolver_git_auth_header`, `resolver_git()`, `resolver_stage_fail_closed()`, the main-then-pin clone, and the exit-code fan-out for 0, 3 (`pr_not_open` / `label_missing`), 75 and 2. That is about 1,000 workflow lines in total.
  - The comments already cross-reference each other ("as in clarify", `plan.yml:331,399,414`), and SEC-001's six resolver sites are among its 31 argv sites.
  - These copies are also the largest interpolated run bodies (EXPR-001, EXPR-002).
- **Recommended fix:**
  - Keep only the bootstrap inline, about 50 lines: clone, pin, and verify `HEAD == resolver_ref`. It must run before any trusted support checkout exists.
  - Move everything after `chmod +x "${resolver_script}"` into `scripts/resolve_integration_ref_step.sh`, run from the **pinned** `${resolver_stage_primary}` copy, the same trust root as `resolve_integration_ref.sh`.
  - Signature: `resolve_integration_ref_step.sh --phase clarify|plan|implement|validate|clarify_respond --repo <owner/repo> --issue <n>`.
  - It writes the existing `GITHUB_OUTPUT` keys unchanged (`ref`, `resolver_status`, `integration_branch_meta`, `pr_not_open`, `pr_not_open_pr`, `label_missing_hold`, `rate_limited_defer`) and `SKIP_PLAN` / phase equivalents to `GITHUB_ENV`.
  - Pin the key set with a contract test like `tests/test_implement_step_scripts_contract.py`.

**DUP-002**
- **Locations:**
  - Inline Telegram alert-relay send blocks: `.github/workflows/implement.yml:4151-4180`, `.github/workflows/update_workflows.yml:2392-2409`, `2448-2465` and `3396-3413`, `.github/workflows/issue_pr_status.yml:1326-1343` and `1723-1737`, `.github/workflows/check_failure_triage.yml:1128-1144`, `.github/workflows/validation-refresh.yml:360-376`, `.github/workflows/test-and-mark-stable.yml:6585-6602`.
  - Script copies: `scripts/implement_handle_guard_block.sh:76-97` and `scripts/gh_helpers.sh:2887-2903`.
- **Severity:** Medium. **Category:** `duplication`.
- **Description:**
  - There are ten inline workflow copies of the relay-then-direct send, plus two in scripts. The canonical version is `_tg_relay_post` in `scripts/tg_helpers.sh:287-334`.
  - The copies have drifted. The canonical function validates `ALERT_RELAY_URL` against `^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$` (line 298) before sending `TG_BOT_SECRET` in the URL path. It also emits `ALERT_RELAY_FALLBACK reason=…` (lines 282-285).
  - The inline copies, for example `implement.yml:4156-4158`, only check the `https://*` prefix and log nothing on fallback.
  - `implement.yml:4140-4141` gives the reason for inlining: `tg_helpers.sh` "may have been cleaned up by the fetched-manifest step in consumer-repo runs".
- **Recommended fix:**
  - Add a self-contained `scripts/tg_relay_send.sh LEVEL TEXT` that sources nothing and re-uses `_tg_relay_post`'s body.
  - Stage it with the other trusted support files under `IMPLEMENT_STAGED_SUPPORT_RUN_DIR` / `SUPPORT_SCRIPTS_DIR`, so the cleanup cannot remove it, and replace the ten workflow blocks with `bash "${…}/tg_relay_send.sh" CRITICAL "${TG_MSG}" || echo "::warning::…"`.
  - Keep the `gh_helpers.sh` copy, since the rate-limit alert must not depend on `tg_helpers.sh`, but add the URL regex to it.

**DUP-003**
- **Locations:** `scripts/review_freshness_ci_failed.sh:62-79`, `scripts/review_autofix_step_changes_lost_redispatch.sh:99-122`, `scripts/review_autofix_step_post_commit_retrigger.sh:183-206`.
- **Severity:** Low. **Category:** `duplication`.
- **Description:** The same review-dispatch candidate ordering appears in three scripts: caller if it is a PR-named wrapper, then `ai-review.yml` / `internal-review.yml`, then a differently named caller, then `review_autofix.yml`. `review_freshness_ci_failed.sh:59-61` says it copies the order "Same order as review_autofix_step_post_commit_retrigger.sh".
- **Recommended fix:**
  - Add `review_dispatch_candidates <caller_workflow>` to `scripts/pr_checks_lib.sh`. It prints one workflow file name per line and includes the `^[A-Za-z0-9._-]+\.ya?ml$` fallback to `internal-review.yml`.
  - Callers keep their own `gh workflow run` call and logging, and loop over `mapfile -t candidates < <(review_dispatch_candidates "${caller_workflow}")`.

**DUP-004**
- **Location:** git Basic-auth header construction, 39 occurrences across 22 files by Grep count.
  - Private helpers already exist: `_asf_git_auth` (`scripts/alert_self_fix.sh:143-155`), `_abg_git_auth` (`scripts/alert_self_fix_break_glass.sh:375-386`), `scripts/pr_checks_lib.sh:5108-5125` and `scripts/review_merge_train.sh:807-825`.
  - Other inline copies include `scripts/unblock_judge.sh:934-936` and `scripts/workflow_failure_heal_intake.sh:1527-1529`, `4284-4286` and `6478-6481`.
- **Severity:** Low. **Category:** `duplication`.
- **Description:** Every site re-implements the same `AUTHORIZATION: basic $(printf 'x-access-token:%s' … | base64 | tr -d '\n')` construction, with inconsistent placement (argv versus env, see SEC-001) and no masking.
- **Recommended fix:** Add to `scripts/gh_helpers.sh`:
  ```bash
  # git_with_token_header TOKEN SERVER_URL git-args… — token as an env-only
  # extraheader (never argv), masked in the job log.
  git_with_token_header()
  {
  	local token="$1" server="${2%/}" header
  	shift 2
  	header="$(printf 'x-access-token:%s' "${token}" | base64 | tr -d '\n')"
  	echo "::add-mask::${header}"
  	GIT_CONFIG_COUNT=1 \
  	GIT_CONFIG_KEY_0="http.${server}/.extraheader" \
  	GIT_CONFIG_VALUE_0="AUTHORIZATION: basic ${header}" \
  		git "$@"
  }
  ```
  - Migrate the script call sites first.
  - The workflow bootstrap sites in SEC-001 cannot source `gh_helpers.sh` before checkout, so they keep an inline copy of the same three lines.

**DUP-005**
- **Locations:** `.github/workflows/mark-stable.yml:1552-1563` and `.github/workflows/test-and-mark-stable.yml:5840-5851`.
- **Severity:** Low. **Category:** `duplication`.
- **Description:** The consumer `repository_dispatch` loop is duplicated in both workflows: the same `REPO_INDEX` counter, the same owner/repo regex, the same warning text and the same `GH_RETRY_IDEMPOTENT=true gh_retry gh api "repos/${REPO}/dispatches"`. Fan-out is inherent here, since `repository_dispatch` has no batch endpoint.
- **Recommended fix:**
  - Move the loop to `scripts/dispatch_stable_released.sh <consumer_file> <event_type>` and call it from both steps.
  - Keep step `name:` / `id:` / `env:` in the workflows (CLAUDE.md §27).
  - Register the script in the test registry.

### Section 4: Expression Size Limit Risk Assessment

**What the repo already guards.**
- `tests/test_workflow_file_size_limit.py:28-98` fails CI for any `steps[].run` string that contains `${{` and is at least 18,000 characters (`RUN_EXPRESSION_GUARD_CHARS`). So no run body can be above the High threshold on a green `main`. *Inference:* every candidate below is under 18,000.
- That test does **not** measure `if:`, `with:`, job-level `env:` or `runs-on:` expressions. A Grep for `if: .{1000,}` matched nothing. The only `if:` line of 800 characters or more is in `.github/workflows/ci.yml`. There is no `actions/github-script` usage. Non-run expressions are therefore low risk today.
- Workflow file size: the 480,000-byte guard (`test_every_workflow_file_is_below_size_guard`) makes the 800 KB / 1 MB concern unreachable. The largest files by line count are `test-and-mark-stable.yml` (6,612 lines), `implement.yml` (6,185), `ci.yml` (5,928), `plan.yml` (5,884) and `review_autofix.yml` (5,247). The last recorded sizes are `implement.yml` at 404,795 bytes (`tests/test_implement_step_scripts_contract.py:14`) and `review_autofix.yml` at 465,643 bytes (`docs/plans/unattended-claude-pipeline-completion-plan.md:237`). Current byte counts could not be measured in this sandbox [NEEDS VERIFICATION with `wc -c`].

**EXPR-001**
- **Location:** `.github/workflows/plan.yml:204-509`, step "Resolve integration ref" (`id: refctx`).
- **Severity:** Medium. **Category:** `expression-limit`.
- **Description:**
  - The body is about 306 lines, and `${{ }}` appears at lines 224-225 (`github.repository`, `github.sha`), 315 and 381.
  - It holds several long prose lines: 445-446 (about 300–370 characters each), 495 (about 210) and 498 (about 430).
  - **Estimated current size:** 16,000–17,900 characters after indent stripping [NEEDS VERIFICATION: measure `len(run)` as the guard test does].
  - **Estimated headroom:** about 100–2,000 characters to the CI guard and about 3,100–5,000 to the 21,000 limit.
- **Recommended fix (smallest):**
  - Add `RESOLVER_SELF_REPO: ${{ github.repository }}` and `RESOLVER_SELF_SHA: ${{ github.sha }}` to the step's `env:`, which already carries `HOLD_EVENT_NAME` and similar values.
  - Replace the four inline expressions. The body then contains no `${{`, so the 21,000 limit no longer applies to it.
  - Longer-term: DUP-001 moves the body into `scripts/`.

**EXPR-002**
- **Location:** `.github/workflows/clarify.yml:115-369`, step "Resolve integration ref".
- **Severity:** Low (Medium if the measured size is 15,000 or more). **Category:** `expression-limit`.
- **Description:** This is a sibling of EXPR-001, about 240 body lines, with `${{ }}` at 146-147, 228 and 271. **Estimated size:** 13,500–16,000 characters; headroom to 21,000 is about 5,000–7,500 [NEEDS VERIFICATION].
- **Recommended fix:** The same `env:` substitution as EXPR-001.

**EXPR-003**
- **Location:** `.github/workflows/implement.yml:4043-4298`, step "Handle no-op implementation".
- **Severity:** Medium. **Category:** `expression-limit`.
- **Description:**
  - The body is about 256 lines. `${{ }}` appears at 4048, 4050, 4281, 4289, 4291, 4295 and 4297.
  - It embeds three prose comment bodies that grow with each incident, the inline Telegram relay (DUP-002), and long one-line strings (4073, 4111, 4116, 4123, 4235, 4237, each about 250–360 characters).
  - **Estimated size:** 15,000–17,000 characters; headroom to 21,000 is about 4,000–6,000 [NEEDS VERIFICATION].
- **Recommended fix:**
  - Replace every inline expression. Lines 4048 (`RUN_URL="${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}"`) and 4050 (`REPO="${{ github.repository }}"`) are themselves inline expressions, so rewrite them to the runner variables: `RUN_URL="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"` and `REPO="${GITHUB_REPOSITORY}"`. Then use `${REPO}` / `${RUN_URL}` at the later sites. Only with all of them replaced does the body leave the expression regime.
  - Then extract the body to `scripts/implement_step_handle_noop.sh`, using the trusted-copy wrapper pattern pinned by `tests/test_implement_step_scripts_contract.py` (#9678, #10409). This also cuts about 14 KB from `implement.yml`.

**EXPR-004**
- **Location:** `.github/workflows/implement.yml:258-463`, step "Precheck approval phase label".
- **Severity:** Low. **Category:** `expression-limit`.
- **Description:** About 205 body lines, with `${{ github.repository }}` at 273, 318, 369, 393 and 405. **Estimated size:** 11,000–14,000 characters; headroom is about 7,000–10,000 [NEEDS VERIFICATION].
- **Recommended fix:** Swap the five occurrences for `${GITHUB_REPOSITORY}` (a runner default env var), so the body stays outside the expression limit as it grows.

### Section 5: Cross-Cutting Concerns

**DEAD-001**
- **Location:** `scripts/gh_helpers.sh:2713-2718` (`gh_rate_limit_breaker_tripped`).
- **Severity:** Low. **Category:** `dead-code`.
- **Description:** No caller exists in `scripts/`, `.github/workflows/` or `workflow-templates/`; Grep finds only its definition and comments. The comment at 2692-2695 says the only consumer (the `orchestrate_poll.yml` self-retrigger) "has been removed". The breaker file it reads is still written by `_gh_rate_limit_trip_breaker` (2702-2711) and read by `gh_rate_limit_breaker_active`, so only this predicate is unused.
- **Recommended fix:** Keep the function. `README.md:5239` documents it as exported by `gh_helpers.sh` for scripts, consumer scripts included, so removing it would break callers with exit 127 and break the naming-immutability rule. Mark it in the header (lines 1-20) as public API kept for consumer repos.

**CONSIST-001**
- **Location:** `scripts/gh_helpers.sh:3891-3968` (`gh_retry_to_file`) and `4017-4091` (`gh_api_json_to_file`).
- **Severity:** Medium. **Category:** `consistency`.
- **Description:** Only `gh_retry` (3740-3880) has the #12200 rate-limit wait cap (`GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS`, 3753-3755 and 3830-3836, returning 75) and the #9927 `GH_RETRY_AFTER_CALL_HOOK` (3746-3748).
  - Both file variants call `_gh_rate_limit_wait_for` without `--max-wait` (3945 and 4067), so a caller that sets the cap can still wait a full reset, up to 600 s per attempt (`_sleep_until_reset`, 2506).
  - Their calls also never reach the hook, which is invoked only in `gh_retry`.
  - Affected callers include `scripts/review_collect_pr_metadata.sh:135-329` (7 calls) and the 27 `gh_api_json_to_file` calls in `scripts/workflow_failure_heal_intake.sh`.
- **Recommended fix:** Port the three blocks — hook invocation, `_ghr_max_wait` parsing with `--max-wait` passthrough, and the final 75 exit — into both functions verbatim. Extend the existing gh_helpers tests to cover all three helpers. Combine with API-001.

**CONSIST-002**
- **Location:** `.github/workflows/sync_ai_labels.yml:137`.
- **Severity:** Low. **Category:** `consistency`.
- **Description:** `if [ "${{ inputs.dry_run }}" = "true" ]` interpolates the input inline, while the same input reaches lines 182 and 271 through `env: DRY_RUN`. It is safe because the input is `type: boolean` (lines 11 and 23), but it differs from the repo's env-pass-through convention and puts the body under the expression regime.
- **Recommended fix:** Add `DRY_RUN: ${{ inputs.dry_run }}` to that step's `env:` and test `"${DRY_RUN}"`.

**CONSIST-003**
- **Location:** `scripts/unblock_judge.sh:3689` versus `6731`.
- **Severity:** Low. **Category:** `consistency`.
- **Description:** The fix-up read uses raw `gh api`, while the run read in the same file uses `gh_retry gh api`. A transient failure on the first aborts `unblock_cancel` with `read_failed` (3693-3694).
- **Recommended fix:** Wrap the read in `gh_retry`. The 404 `continue` still works, because `gh_retry` returns 1 at once on `HTTP 404` (`_is_gh_permanent_failure`) and keeps stderr in the redirected `err_file` [NEEDS VERIFICATION that gh_retry's escaped stderr warnings still contain `HTTP 404` for the `grep` at 3692]. API-003 supersedes this if adopted.

**TODO/FIXME/HACK markers.** Grep for `\b(TODO|FIXME|HACK|XXX)\b` across `scripts/*.sh`, `scripts/*.py` and `.github/workflows/*.yml` matched only `scripts/files_touched_scope_guard.py:1394`, which is a string-exclusion comment, not a debt marker. No action.

**DEBT-001 (runner concurrency, CLAUDE.md §33)**
- **Location:** `.github/workflows/drift-audit.yml:3-39`, with `scripts/drift_audit.sh:6-14`.
- **Severity:** Low. **Category:** `tech-debt`.
- **Description:** The daily cron (`0 3 * * *`) starts a runner, checks out the repo and runs `drift_audit.sh`, which exits 0 at once unless `DRIFT_AUDIT_ENABLED` is `1`, `true`, `yes` or `on`. The variable defaults to `'false'` (line 30), so a default install spends one runner slot per day doing nothing.
- **Jobs per event:** 1 now, 0 after the fix when disabled; enabled runs are unchanged. `timeout-minutes: 60` is unchanged and no awaited result moves.
- **Recommended fix:** Add a job-level condition. GitHub's string `==` is case-insensitive, so this matches the script's parse:
  `if: vars.DRIFT_AUDIT_ENABLED == 'true' || vars.DRIFT_AUDIT_ENABLED == '1' || vars.DRIFT_AUDIT_ENABLED == 'yes' || vars.DRIFT_AUDIT_ENABLED == 'on'`
  `tests/test_consumer_activation_gates.py` (lines 188-199) fails on any `vars.<NAME> == 'true'` whose variable is classified in neither `gates` nor `not_consumer_opt_in` of `.github/ai/consumer_activation_gates.json`. Unless `DRIFT_AUDIT_ENABLED` is already listed there, add it to `not_consumer_opt_in` with a reason in the same change.

**DEBT-002 (runner concurrency, CLAUDE.md §33)**
- **Location:** `.github/workflows/internal-memory-maintenance.yml:1-27` and `.github/workflows/memory_maintenance.yml`.
- **Severity:** Low. **Category:** `tech-debt`.
- **Description:**
  - This is the only scheduled entry point whose called workflow has no `concurrency:` group at any level. Grep found none in `memory_maintenance.yml`.
  - Its other trigger is `workflow_dispatch` with `history_trim` / `history_restore` inputs (lines 6-18), which rewrite ai-memory history. A manual restore can therefore overlap the monthly scheduled trim (`0 3 1 * *`).
  - *Inference:* the lease push in `scripts/ai_memory_history_trim.py apply` (referenced at `memory_maintenance.yml:540-561`) mitigates lost updates [NEEDS VERIFICATION].
  - For comparison, `internal-orchestrate-poll.yml` inherits a job-level group (`orchestrate_poll.yml:138-143`).
- **Jobs per event:** unchanged at 1; overlapping runs queue instead of running concurrently. The 20-minute job timeout is unchanged.
- **Recommended fix:** Add `concurrency: { group: ai-memory-maintenance-${{ github.repository }}, cancel-in-progress: false }` to the `memory_maintenance` job in the reusable `.github/workflows/memory_maintenance.yml` (line 15), not to the caller job `maintenance` in `internal-memory-maintenance.yml:25`, so consumer wrappers are covered too. It writes state, so it must never cancel in progress.

**Runner-concurrency checks with no finding.**
- `runner-scaler-health-probe.yml:23-27` already documents its §26 justification for a separate job that runs every 10 minutes.
- `ci_pr_quick.yml` has `paths-ignore` and a `cancel-in-progress: true` group.
- The consumer dispatch loops (DUP-005) are inherent fan-out with no batch API.
- No per-item `gh workflow run` fan-out was found. The three retrigger loops (DUP-003) stop at the first successful candidate.

### Section 6: Summary & Severity Matrix

#### 6A. Findings Summary Table

| Severity | Count | IDs |
|---|---|---|
| Critical | 0 | — |
| High | 0 | — |
| Medium | 8 | BUG-001, SEC-001, API-001, CONSIST-001, DUP-001, DUP-002, EXPR-001, EXPR-003 |
| Low | 19 | BUG-002, BUG-003, SEC-002, SHELL-001, API-002, API-003, API-004, API-005, BATCH-001, DUP-003, DUP-004, DUP-005, EXPR-002, EXPR-004, DEAD-001, CONSIST-002, CONSIST-003, DEBT-001, DEBT-002 |

#### 6B. Estimated Remediation Scope

| Category | Files Touched | Estimated Effort |
|---|---|---|
| Critical/High bug fixes | None (no Critical/High findings) | Small |
| API call optimization | `scripts/gh_helpers.sh`, `.github/workflows/implement.yml`, `scripts/unblock_judge.sh`, `scripts/plan_split_dispatch.sh`, `scripts/review_rb_judge.sh`, `scripts/review_autofix_step_deterministic_skip_merge.sh` | Medium |
| Code modularization | `.github/workflows/{clarify,plan,implement,validate,orchestrate_clarify_respond,update_workflows,issue_pr_status,check_failure_triage,validation-refresh,test-and-mark-stable,mark-stable}.yml`; new `scripts/resolve_integration_ref_step.sh`, `scripts/tg_relay_send.sh`, `scripts/dispatch_stable_released.sh`; `scripts/gh_helpers.sh`, `scripts/pr_checks_lib.sh` and 3 review retrigger scripts | Large |
| Expression size reduction | `.github/workflows/plan.yml`, `.github/workflows/clarify.yml`, `.github/workflows/implement.yml` | Small |
| Medium/Low fixes | `.github/workflows/implement.yml`, the 8 workflows with argv `http.extraHeader` sites (SEC-001), `scripts/gh_helpers.sh`, `.github/workflows/plan.yml`, `.github/workflows/test-and-mark-stable.yml`, `.github/workflows/sync_ai_labels.yml`, `.github/workflows/drift-audit.yml`, `.github/workflows/memory_maintenance.yml`, `scripts/unblock_judge.sh` | Medium |
## API Call Consolidation & Dead-Call Analysis (2026-12-30)

### Safety Tag Legend
- **`SAFE_TO_MERGE`**: the implement stage may apply the fix directly. Both calls hit the same endpoint with the same filters, pagination and auth, in the same function or step. Nothing writes in between, failures behave the same, no concurrency boundary is crossed, and every cache contract is kept.
- **`NEEDS_VERIFICATION`**: the change looks correct, but at least one of those conditions can't be proven by reading the code. The verification steps listed must pass before anyone implements it.
- **`RISKY_SKIP`**: listed for visibility only and must not be auto-implemented. It touches pagination, retry or rate-limit code, auth probes, race-defending paths, or contractual log keys.

### Consolidation Candidates (MERGE-###)

**MERGE-001: one GraphQL call for closing references plus the body-text fallback in `review_collect_pr_metadata.sh`**
- **Safety tag:** `NEEDS_VERIFICATION`
- **Calls involved:**
  - `scripts/review_collect_pr_metadata.sh:329-334`: the closing-references query.
  - `scripts/review_collect_pr_metadata.sh:135`: inside `_fetch_linked_issue_bodies_graphql` (lines 80-180), called from line 384 only when the first call returns `[]` (lines 370-396).
  - The fallback numbers are already known at lines 310-320, before the first call.
- **Current → proposed call count:** 2 → 1 GraphQL calls per review run when closing references are empty and the PR title or body names an issue. The common path stays at 1.
- **Endpoint:** `POST /graphql`, using `repository.pullRequest(number).closingIssuesReferences(first:50)` and up to 20 `issueOrPullRequest(number:)` aliases.
- **Evidence:**
  ```bash
  -f query='query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){pullRequest(number:$number){closingIssuesReferences(first:50){nodes{number title body author{login} authorAssociation labels(first:50){nodes{name}}}}}}}' \
  ```
  ```bash
  if [ "${_linked_context_raw}" = "[]" ] && [ "${LINKED_ISSUE_FALLBACK_NUMBERS_JSON}" != "[]" ]; then
  ```
  - The two queries select the same fields per node: `number`, `title`, `body`, `author{login}`, `authorAssociation` and `labels(first:50)` (compare lines 98-116 with line 333).
  - The log at line 393 notes that GitHub leaves closing references empty on a non-default base branch. *Inference:* orchestrator sub-PRs that target `orchestrator/project-*` integration branches pay both calls on every review.
- **Proposed fix:**
  1. When `LINKED_ISSUE_FALLBACK_NUMBERS_JSON` is not `[]`, append the `iN: issueOrPullRequest(...)` fragments built at lines 94-117 to the query at line 333. Use the same 20-issue cap as `_FALLBACK_MAX_ISSUES` (line 374), and drop `--jq` so the whole response is kept.
  2. Split the response into `_linked_raw` (from the closing-references nodes) and `_fallback_json` (from the aliases, using the transform at lines 150-166).
  3. At line 384, reuse `_fallback_json` instead of calling `_fetch_linked_issue_bodies_graphql` again.
  4. Keep the function as the fallback when the combined call fails. Document the call contract in the style of the existing docstring (lines 69-79).
- **Safety rationale:** the endpoint, auth (`GH_TOKEN`) and scope (the script's top level) are the same, but error handling is not. Fallback numbers come from free text and may not exist, and a NOT_FOUND alias can make `gh api graphql` exit non-zero. That would flip `_linked_fetch_ok` (lines 346-355) and stop `LINKED_ISSUES_JSON` from being exported, and `review_autofix_step_cache_linked_issues.sh:16` depends on that export.
- **Downstream signal (verification):**
  1. Confirm the exit status of `gh api graphql` when the response has both `data` and an `errors[].type == "NOT_FOUND"` entry for one alias.
  2. If it exits non-zero, the combined call must fail open by re-running today's closing-references-only query, so `_linked_fetch_ok` and `LINKED_ISSUES_JSON` behave as before.
  3. Confirm that `${LINKED_ISSUES_RAW_FILE}.status` becomes `ok` under exactly the same conditions as lines 362-369 and 389-392 (no truncation, every fallback alias hydrated).

**MERGE-002: per-issue label reads in the post-merge validate dispatch**
- **Safety tag:** `NEEDS_VERIFICATION`
- **Calls involved:**
  - `scripts/review_autofix_step_post_merge_validate_dispatch.sh:115-130`: a `gh issue view --json labels` read for each issue whose `labels_known != true`.
  - Line 108 sets `labels: null` for every number found by the PR-text fallback.
- **Current → proposed call count:** N → ceil(N/20). N is the number of issue references in the PR title or body, and nothing caps it on this path; `review_collect_pr_metadata.sh:374` caps the same parse at 20 elsewhere.
- **Endpoint:** `POST /graphql` (what `gh issue view --json labels` issues), replaced by aliased `issueOrPullRequest(number:){ ... labels(first:100){nodes{name}} }`.
- **Evidence:**
  ```bash
  issue_nodes_json="$(printf '%s\n' "${issue_numbers}" | jq -Rsc 'split("\n") | map(select(length > 0)) | map({number: tonumber, labels: null})')"
  ```
  ```bash
  if issue_labels="$(gh_retry gh issue view "${issue_number}" --repo "${REPOSITORY}" --json labels --jq '.labels[].name' 2>/dev/null)"; then
  ```
  This is a per-item read inside a loop, which CLAUDE.md §15 says should be batched.
- **Prior verdict:** "intentionally deferred" (`analysis/recommendation-processing-report.md:255`) and "VALID-BUT-RISKY … needs payload-parity verification" (line 589). The body has since moved out of `review_autofix.yml` into this script. The net-new detail is the parity data and fail-open shape below.
- **Proposed fix:**
  - Just before the `while` loop (line 115), when any node has `labels == null`, run one `gh_retry gh api graphql` with `iN: issueOrPullRequest(number:N){... on Issue{number labels(first:100){nodes{name}}} ... on PullRequest{number labels(first:100){nodes{name}}}}`. Follow the pattern of `_fetch_linked_issue_bodies_graphql` (`review_collect_pr_metadata.sh:80-180`) and the batch helpers named in CLAUDE.md §15.
  - Fill `labels` in `issue_nodes_json` only for aliases that came back non-null.
  - If the batch fails or an alias is null, leave `labels: null`. The existing per-issue read at line 119 then runs, and its warning-and-`continue` path at lines 126-128 is unchanged.
- **Safety rationale:**
  - The auth is the same (job `GH_TOKEN: secrets.GH_PAT`, `review_autofix.yml:992`).
  - The loop's only write (`--remove-label` at line 151) runs on an issue after its own read, so prefetching labels for later issues doesn't change what they would read.
  - It is not `SAFE_TO_MERGE` because the per-issue `validation_label_unknown` result has to come through a new fallback branch.
- **Downstream signal (verification):**
  1. Confirm that the gh version in use reads `labels(first:100)` for `issue view --json labels`, the same as the gate's query (`review_autofix_step_evaluate_gate.sh:252`).
  2. Confirm that `gh issue view` on a PR number succeeds today, so `issueOrPullRequest` is the matching selector.
  3. Add a test showing that a failed batch call leads to the same per-issue warnings and the same exit code as today.

**MERGE-003: PR labels read plus PR metadata read in `review_enable_auto_merge.sh`**
- **Safety tag:** `RISKY_SKIP`
- **Calls involved:**
  - `scripts/review_enable_auto_merge.sh:272`: a paginated read of the PR's labels.
  - `scripts/review_enable_auto_merge.sh:343`: a full PR read.
  - `scripts/review_enable_auto_merge.sh:172`: a PR head-SHA read, inside `reviewed_head_is_current_for_labels` (lines 163-181), reached on the e2e path at line 275.
- **Current → proposed call count:** 2 per run (labels at 272, PR at 343) or 2 on the e2e path (272 and 172), down to 1 hypothetical hoisted PR read. Each PR read is plain `gh api`; the labels read paginates at 100 per page.
- **Endpoints:**
  - `GET /repos/{o}/{r}/issues/{n}/labels?per_page=100` with `--paginate`.
  - `GET /repos/{o}/{r}/pulls/{n}` (twice).
- **Evidence:**
  - The PR response already carries `labels[]`, and the gate already treats that array as the full label set: `labels: ((.labels // []) | map(.name))` at `review_autofix_step_evaluate_gate.sh:138`, consumed as `pr_labels` at line 166.
  - Hoisting the line-343 read above the e2e check would cover the label test, the head check at line 172, and the later `head.ref` / `head.sha` / `base.ref` reads (lines 354, 375 and 388).
- **Proposed fix (not for auto-implementation):** move the line-343 read up to just before line 271. Derive `PR_LABELS_RAW` from `.labels[].name`, and let `reviewed_head_is_current_for_labels` accept the cached `.head.sha` on the e2e path.
- **Safety rationale:**
  - **Pagination:** the merge would replace a `--paginate` read. The comment at lines 261-270 shows that read was added for PRs carrying more than 30 labels (Copilot review #3 on PR #1823). That GitHub returns every label on a PR's `labels` array is not verified here.
  - **Contractual log key:** a failed hoisted read would emit `AUTOFIX_MERGE_SKIPPED … reason=pr_state_unavailable` (line 348, #10260) on paths that log the e2e warning at line 290 today.
  - **Deliberate freshness:** the read at line 172 is documented as a deliberate fresh read on the early exits (lines 170-171).
- **Downstream signal (manual review):**
  1. A maintainer must confirm from GitHub REST docs or a test PR with 100 or more labels that `pulls/{n}.labels` is never truncated.
  2. They must accept the change in which log line fires for which failure, and update the `AUTOFIX_MERGE_SKIPPED` contract tests.
  3. Until both are done, leave all three calls as they are.

### Redundant Re-Fetch (REUSE-###)

**REUSE-001: the post-merge validate dispatch re-runs the gate's identical closing-references query**
- **Safety tag:** `NEEDS_VERIFICATION`
- **Calls involved:**
  - `scripts/review_autofix_step_evaluate_gate.sh:248-259`: gate job, step `evaluate`.
  - `scripts/review_autofix_step_post_merge_validate_dispatch.sh:60-74`: the `post-merge-validate-dispatch` job, which `needs: gate` (`review_autofix.yml:983-999`).
- **Current → proposed call count:** 2 → 1 per merged PR when the gate's lookup succeeded with `[]` and the PR title or body is non-empty. That state and a failed gate lookup are the two states in which the job runs with an empty linked-issue cache, and only the first is saved (a failed lookup still needs the live query); see the job condition at `review_autofix.yml:990` and the `definitely_empty` rule at `evaluate_gate.sh:260-264`.
- **Endpoint:** `POST /graphql` with `pullRequest.closingIssuesReferences(first:50){nodes{number labels(first:100){nodes{name}}}}`. The query string and `--jq` are byte-for-byte the same at `evaluate_gate.sh:252-253` and `post_merge_validate_dispatch.sh:65-66`.
- **Evidence:**
  ```bash
  # evaluate_gate.sh:255-256 (success, possibly [])
  POST_MERGE_LINKED_ISSUES_JSON="$(printf '%s' "${_post_merge_linked}" | jq -c '.' 2>/dev/null || echo '[]')"
  post_merge_linked_issues_cache_known="true"
  ```
  ```bash
  # post_merge_validate_dispatch.sh:60
  if [ "${issue_nodes_json}" = "[]" ]; then
  ```
  The gate exports only the JSON (lines 3222-3224; job outputs at `review_autofix.yml:412-414`). The dispatch job therefore can't tell "known empty" from "lookup failed", so it re-queries in both cases.
- **Prior verdict:** `analysis/recommendation-processing-report.md:1302` marked "reuse the linked-issue snapshot after merge" as already implemented. That verdict covers a non-empty cache and the both-empty skip. It does not cover the known-empty-with-text case, which `analysis/workflow-optimization-2026-10-17-3.md:719` and `analysis/workflow-optimization-2026-10-23-5.md:659-661` raised without a recorded verdict.
- **Proposed fix:**
  - In `evaluate_gate.sh`, next to line 3223, emit `post_merge_linked_issues_known=${post_merge_linked_issues_cache_known:-false}`. The `:-false` is required: the variable is assigned only inside the `POST_MERGE_DISPATCH=true` block (`evaluate_gate.sh:245-265`), and the script runs under `set -euo pipefail` (line 10), so a bare reference aborts every ordinary review run with "unbound variable". The name was grepped: it appears only in `analysis/`, never in `scripts/` or `.github/`. Do not reuse the local variable name as the output name.
  - In `review_autofix.yml`, add it to the gate `outputs:` block after line 414, and set `POST_MERGE_LINKED_ISSUES_KNOWN: ${{ needs.gate.outputs.post_merge_linked_issues_known }}` after line 999.
  - Change `post_merge_validate_dispatch.sh:60` to `if [ "${issue_nodes_json}" = "[]" ] && [ "${POST_MERGE_LINKED_ISSUES_KNOWN:-false}" != "true" ]; then`. The `:-false` default follows CLAUDE.md §4.
- **Safety rationale:**
  - Both calls use `secrets.GH_PAT`, and the two jobs run one after the other, so no parallel job depends on either.
  - The gate's read at line 248 is plain `gh api` with no retry, so "known" is set only on success, and a failure still falls back to the live query.
  - It is not `SAFE_TO_MERGE` because it crosses a job boundary and adds a new output.
- **Downstream signal (verification):**
  1. Re-run `rg -n 'post_merge_linked_issues_known|POST_MERGE_LINKED_ISSUES_KNOWN' scripts .github` and confirm there are 0 hits.
  2. Confirm that `closingIssuesReferences` on an already-merged PR can't change between the gate and dispatch jobs, or accept that edge case in writing.
  3. Measure `review_autofix.yml` with `wc -c` after the 2-line addition and confirm it stays under the 480,000-byte guard (CLAUDE.md §27).
  5. Run the gate with `POST_MERGE_DISPATCH=false` and confirm it exits 0 and writes `post_merge_linked_issues_known=false`.
  4. Add a test that an unset env var falls through to the live query.

### Dead Calls (DEAD-API-###)
No findings.
- A targeted search for GETs whose output and exit status are both thrown away found only `scripts/workflow_failure_heal_intake.sh:6446`.
- That call is `_branch_exists`, an existence probe whose exit status the caller uses, so it is not dead.

### Cross-References to Deep Audit Section
- API-001: RISKY_SKIP — the fix changes retry behaviour inside the `gh_api_json_to_file` loop (`gh_helpers.sh:4033-4082`) for every caller. Net-new detail:
  - `_is_gh_permanent_failure` (`gh_helpers.sh:2487-2490`) doesn't match 403, so rate-limit 403s still reach `_is_gh_rate_limit`, in the same order as `gh_retry_to_file:3930-3940`.
  - The new check belongs only in the failed-command branch (from line 4058). The invalid-JSON success branch (lines 4036-4057) must keep retrying.
- API-002: RISKY_SKIP — the proposed `comments(last:100)` replaces a `--paginate` comments read, which changes page boundaries. Issues with more than 100 comments would silently drop older no-op markers.
- API-003: RISKY_SKIP — this is the unblock judge's cancel path. Net-new detail:
  - `cancel_fixups` (`scripts/unblock_actions.py:969-989`) reads only `number`, `state == "open"` (lowercase), `user.login`, `body`, and whether a `pull_request` key exists. A GraphQL mapping must lowercase `state` and build `user.login` from `author.login`; `labels`, `title` and `stateReason` are not needed.
  - A deleted fix-up becomes a NOT_FOUND alias. That must fall back to the REST loop, not return `read_failed`.
- API-004: NEEDS_VERIFICATION — the proposed listing is a single page (`actions/workflows?per_page=100`). This repo has 70 files under `.github/workflows/` today. Keep the per-file reads at `plan_split_dispatch.sh:125-132` as the fallback when `total_count > 100`. The consumer 404 at line 126 is already a single attempt, because `gh_retry` treats 404 as permanent.
- API-005: RISKY_SKIP — this is a race-defending path: the comment at `review_rb_judge.sh:1369-1372` and the reconciliation reads at lines 1354 and 1388. Also, `gh issue edit --remove-label` looks up label names itself before the mutation [NEEDS VERIFICATION], so the "1 call" estimate may be 2 or more and saves nothing when N ≤ 2.
- BATCH-001: NEEDS_VERIFICATION — net-new: add the issue node `id` and an alias `repository{label(name:"ai:ready-to-merge"){id}}` to the existing closing-references query at `review_autofix_step_deterministic_skip_merge.sh:419-425`. The batched `addLabelsToLabelable` mutation then needs no separate lookup: N POSTs become 1 mutation and 0 extra reads. Keep the per-issue warning at line 440 by falling back to the POST loop if the mutation fails.

### Summary Counts
These counts cover this pass's own findings. The Deep Audit tags are in the cross-reference list above.

| Tag | Count | IDs |
|---|---|---|
| SAFE_TO_MERGE | 0 | — |
| NEEDS_VERIFICATION | 3 | MERGE-001, MERGE-002, REUSE-001 |
| RISKY_SKIP | 1 | MERGE-003 |

### Implement-Stage Handoff
- No SAFE_TO_MERGE findings in this pass.