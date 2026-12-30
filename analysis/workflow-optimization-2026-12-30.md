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
