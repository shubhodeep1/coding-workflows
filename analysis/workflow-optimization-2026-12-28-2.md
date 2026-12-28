<!-- workflow-log-analysis: window_start=2026-12-28T00:26:58Z window_end=2026-12-28T04:11:25Z run=52221902689 -->
## Executive Summary

- **Data gaps (read first).** `coverage.repositories_truncated` lists **shubhodeep1/coding-workflows**: it hit the 1,000-run page limit, so only part of its runs are listed. No repository is in `repositories_failed`. The full run-logs directory (`/home/runner/work/_temp/workflow-log-output`) was not mounted in this sandbox, so every claim below rests on `analysis_context.json` (deep-dive rows and `log_summary` fields) plus reads of the current code. The window is about 3.7 h (2026-12-28 00:31–04:12 UTC), with successful runs sampled at 7%. `insufficient_data` is false.
- **R1: review/autofix labels a skipped push as `push_failed`** (high confidence on the code path). Run 52199404477 in coding-workflows failed in `review / codex-agent` → `Detect merge conflicts` (92 s), yet `root_failure_class=push_failed`. `scripts/review_autofix_step_iteration_summary.sh:765-766` returns `push_failed` whenever a commit exists but was not pushed. Because the push step is gated on `success()` (`review_autofix.yml:4808`), a failure in an earlier step is reported as a push failure, and `workflow_failure_heal.py:5054-5055` passes that reason on to heal. That run spent $10.38 in Claude calls (96 turns) and pushed nothing. **Impact:** heal and the analysis now see the real failing step. Confidence: high.
- **R2: the heal-report step can use up its job's whole timeout.** In implement run 52219061532, the implement job failed in 22 s, then `heal-report` → `Report the failed run to workflow failure heal` ran 609 s. That job has `timeout-minutes: 10` (`implement.yml:6097`). `gh_retry`'s primary rate-limit wait sleeps up to 600 s (`gh_helpers.sh:2483`, `3720-3726`) and ignores `GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS`. **Impact:** about 10 runner-minutes saved per affected failed clarify/plan/implement run, and a logged skip instead of a silent timeout. Confidence: medium; the cause is an inference without step logs.
- **R3: 2 of the 5 failures carry no root-failure class**, though their scripts already print fixed reason tokens: promote cycle-finish 52207211433 (`PROMOTE_CYCLE_FAILED reason=`) and Runner Env Gap Check 52198099489 (`ENV_GAP_CHECK outcome=`). The fix is a collector-only fallback. Confidence: high.
- **S1: memory `retrieve` takes 30.7–33.2 s on every sampled review/implement run** (52199404477, 52202838730, 52207924904). The collector cannot yet split branch read from selection. **Impact:** up to about 30 s per memory-using run on the critical path once the cause is confirmed. Confidence: medium.
- **Overall health is good.** 5 failures in 1,347 runs (0.37%; 0.82% excluding "other"). Claude cache hit rate is 0.942, up from 0.900 in the 2026-12-20 report. OpenRouter `cache_hit_rate` is 0.818 with coverage 1.0. There were 0 `BREAK_GLASS`, 0 `CONTEXT_BUDGET_WARN`, 0 runtime Semble fallbacks and no 429s. Confidence: high.

## Speed Optimizations

**S1. Split memory-retrieve latency into branch read and selection** (critical path; review/autofix and implement)
- **Evidence:** `ai_memory.retrieve_duration_ms_max` is 33,195 ms (52199404477, `llm`), 30,971 ms (52202838730, `llm`) and 30,733 ms (52207924904, `plain`), all in coding-workflows. The run that fell back to `plain` keywords took as long as the `llm` runs.
- **Root cause (inference):** either the memory-branch clone in `read_memory_root_from_branch`, or the keyword LLM call. That call uses `urlopen(..., timeout=30)` with `_KEYWORD_MAX_RETRIES = 3` (`scripts/ai_memory_lib.py:2156`, `2234`). One timed-out attempt followed by a fast success or fast failures would give about 31 s whatever the method.
- **Exact change:** `scripts/ai_memory.py:372` already emits `select_duration_ms`. Add `retrieve_select_duration_ms_max` to `AI_MEMORY_SUMMARY_INT_KEYS` in `scripts/collect_workflow_logs.py`, with the same exact-`op=="retrieve"` max and the same bounding as `retrieve_duration_ms_max` (lines 318, 820-823, 3348). Pass it through in `scripts/analyze_workflow_logs.py`. If selection turns out to dominate, the follow-up is to lower the per-attempt keyword timeout, with the `plain` fallback unchanged.
- **Estimated savings:** none directly. It enables up to about 30 s per memory-using run (4 retrieves in sampled runs this window).
- **Risk:** low; collector only.
- Finding check: new — 12-26 M1 (report line 2568, applied) added only the emitter and the total max. `analysis/workflow-optimization-2026-12-27.md` and `-12-28.md` propose the same split but have no verdict yet (not in the processing report). The field is absent from the collector on this ref.

**S2. Skip `sync-issue-status` on consumer updater-PR merges** (micro-optimization; frees runner slots during release roll-outs)
- **Evidence:**
  - fun-token-multi-chain 52221888133: 147 s run, about 120 s of it waiting for a runner, `No linked issues found for PR #1192 (even after body/title fallback)`.
  - multi-user-ai-agent 52221821266: 122 s run, about 94 s waiting, same message for PR #404.
  - Both PRs carry the `ai:update-workflows-pr:v1` marker. The `issue_pr_status` family has a runner-wait p50 of 107 s and p95 of 125 s.
- **Root cause:** `activation-verify` already skips same-repository `auto/update-workflows-*` and `ai-sync/stable` heads (`.github/workflows/issue_pr_status.yml:1395`). `sync-issue-status` (line 34) has no such guard, and updater PRs link no issues by construction.
- **Exact change:** add a job-level `if:` to `sync-issue-status` that mirrors the head-ref clause of line 1395. `activation-verify` uses `always()`, so it is unaffected. The plan must first confirm that the job has no duty for updater PRs beyond issue sync.
- **Estimated savings:** about 1 runner job (30–50 s of compute plus a queue slot) per consumer per stable release; 7 consumers.
- **Risk:** low to medium. The rollback is removing the `if:`.
- Finding check: new — the processing report has no row on `sync-issue-status` for updater PRs. The guard is absent on this ref.

## Cost Optimizations

**Spend this window:** Claude $40.27 (27 calls, 392 turns, 372,319 output tokens, 54.1M cache-read / 3.3M cache-write). OpenRouter: 13 calls, 1,073,318 prompt / 123,471 completion tokens.
- Largest single run: implement 52207924904 at $16.17, with 154 turns over 7,105 s across `IMPLEMENT`, `IMPLEMENT_REPAIR` and `SUMMARISER`.
- review_autofix: $22.18 across 18 Claude calls.
- The failed review run 52199404477 cost $10.38 and produced no pushed change; see R1.

**Model and panel value:** Opus raised 9 findings, 2 of them lone and both accepted. Sonnet (7), gpt-6-luna (3) and glm-5.3-flash (5) raised only shared findings. With 3 runs carrying finding lines, that is too few to justify changing the panel; no change is recommended.

**Semble:** 3 queries, 137,830 bytes (about 45.9 KB per query), 22 sources, 0 static-duplicate bytes, 0 runtime fallbacks. Semble is adding source context without duplicating static context. **Serena:** no telemetry (it is disabled in the consumer configs shown in the `log_summary` fields).

**C1. Stop paying about 10 runner-minutes for each heal-report that hangs** (runner cost; same change as R2)
- **Evidence:** 52219061532: a 609 s heal-report step after a 22 s failed implement job.
- **Root cause, exact change and risk:** see R2.
- **Estimated savings:** about 9–10 runner-minutes per affected failed phase run.
- **Quality risk:** none; the report becomes a logged skip instead of a timeout.
- Finding check: new — the processing report has no row about heal-report duration. `gh_retry` has no wait cap on this ref (`gh_helpers.sh:3720-3726`).

## Reliability Improvements

**R1. Stop labelling a skipped push as `push_failed`; record why `Detect merge conflicts` exits non-zero**
- **Failure evidence:** coding-workflows 52199404477 (review_autofix, PR #12313). `failure_point` = `review / codex-agent` → `Detect merge conflicts` (step 92 s, job 3,292 s). `root_failure_class=push_failed`. Slowest step: `Pre-push affected-test gate`, 948 s.
- **Root cause category:** misattribution plus an unclassified script error.
  - `determine_finalize_reason` returns `push_failed` when `push_needed and not edits_pushed` (`scripts/review_autofix_step_iteration_summary.sh:651-653`, `765-766`).
  - `Push all pending commits` is gated on `success()` (`review_autofix.yml:4808`), so a failure in any earlier step makes the push look failed.
  - The detect script runs under `set -euo pipefail` (`scripts/review_autofix_step_detect_merge_conflicts.sh:7`). Its unguarded commands include `git reset --hard` (line 66), `git clean` (70), `git_ref_health_check.sh repair` (91) and `git fetch` of the base (92). Every handled merge path ends with `exit 0` (lines 332, 376, 399), so a non-zero exit means one of those unguarded commands failed. Nothing logs which one (inference).
- **Exact fix (two additive parts):**

```bash
# scripts/review_autofix_step_push_pending_commits.sh, first executable line:
echo "AUTOFIX_PUSH_ATTEMPTED=true" >> "$GITHUB_ENV"

# scripts/review_autofix_step_detect_merge_conflicts.sh, after `set -euo pipefail`:
trap 'echo "MERGE_DETECT_RESULT outcome=error rc=$? line=${LINENO}"' ERR
```

```python
# scripts/review_autofix_step_iteration_summary.sh, determine_finalize_reason(),
# immediately before the existing `push_failed` return:
if push_needed and not edits_pushed and not bool_env("AUTOFIX_PUSH_ATTEMPTED"):
    return "push_not_attempted"
```

  Mirror the same split in `push_slot` (lines 651-653). Before merging, confirm that `_FAILURE_REASON_RE` in `scripts/workflow_failure_heal.py` accepts the new token. Both new names are unused on this ref (checked).
- **Expected impact:** every "commit made but not pushed" review failure gets its real step named. Heal issues stop chasing a push problem that did not happen.
- **Rollback / fail-open:** `push_failed` keeps its meaning when the push step ran. If the variable is unset, the only change is the more specific reason. The ERR trap only prints.
- Finding check: new — no processing-report row covers `finalize_reason` attribution. The `success()`-gated push and the inferred `push_failed` are present on this ref.

**R2. Keep the phase heal reporter inside its 10-minute job budget**
- **Failure evidence:** coding-workflows implement 52219061532 (issue 12284). The `implement` job failed at `Precheck approval phase label` after 22 s. The slowest step was `implement / heal-report` → `Report the failed run to workflow failure heal` at 609 s. The run took 650 s in total.
- **Root cause category:** wait budget larger than the job budget (inference; no step log available).
  - The heal-report job has `timeout-minutes: 10` (`implement.yml:6097`; clarify and plan use the same reporter).
  - `scripts/workflow_failure_heal_phase_report.sh:212` reads the issue through `gh_retry`.
  - On a primary rate limit, `gh_retry` sleeps up to 600 s through `_sleep_until_reset` (`gh_helpers.sh:2475-2490`, `3720-3726`). Unlike `gh_api_retry` (line 3473), it never checks `GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS`.
  - A single wait can therefore outlast the job and kill it before the reporter's "never fails" log line.
- **Exact fix:** in the reporter, route the issue, identity and comment reads through `gh_api_retry` with `GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="${WORKFLOW_HEAL_REPORT_RL_MAX_WAIT_SECS:-240}"`. The new variable has a default (§8) and its name is unused (checked). A wait beyond the cap then hits the existing `skip reason=issue_fetch_failed` line (line 214) and exits 0. Also add `elapsed_s=` to that skip line and the `dispatched` line.
- **Expected impact:** no heal-report job timeouts, and every outcome is logged.
- **Rollback / fail-open:** set the variable to 600 to restore today's behaviour. The reporter still always exits 0.
- Finding check: new — the processing report has no heal-report row; the 600 s wait without a cap is present on this ref.

**R3. Collector fallback root-failure classes for promote-cycle and env-gap failures**
- **Failure evidence:**
  - 52207211433, `Promote main to stable [cycle-finish] [gate:52194351475]`: failed at `Run the promote cycle` after 8 s, `root_failure_class` absent.
  - 52198099489, `Runner Env Gap Check`: failed at `Scan do-runner job logs` after 646 s, `root_failure_class` absent.
- **Root cause category:** observability gap. Both scripts already print fixed tokens:
  - `fail_cycle` prints `PROMOTE_CYCLE_FAILED reason=<finish_state_unavailable|finish_state_mismatch|finish_not_due|smoke_gate_timeout|...>` (`scripts/promote_main_cycle.sh:771-778`).
  - The env-gap scanner prints `ENV_GAP_CHECK outcome=<gaps|error|partial|clean> ... api_calls=` (`tools/runner_scaler/env_gap_check.py:433-437`).
  - The collector reads only `REVIEW_AUTOFIX_RUN_SUMMARY_V1` and `IMPLEMENT_RUN_RESULT` (`scripts/collect_workflow_logs.py:2776-2859`).
- **Exact fix:** in `_apply_root_failure_class_from_full_logs`, add two fallbacks in the style of `_root_failure_class_from_implement_run_result`: the last `PROMOTE_CYCLE_FAILED reason=` token, and `env_gap_<outcome>` from the last `ENV_GAP_CHECK outcome=` line. Validate both with `ROOT_FAILURE_CLASS_RE`.
- **Expected impact:** 2 of the 5 failures in this window become classifiable with no workflow change.
- **Fail-open:** a missing or malformed line yields `None`, as today.
- Finding check: new — the collector has no parser for either prefix on this ref. Prior rows (1295 `PROMOTE_CYCLE_FAILED` naming, 12-22 O1) cover the emitters, not the collector.

**Other failures:**
- **CI quick 52221823447:** `Prompt template parity (quick)` failed on `tests/test_assemble_prompt.py` after 1 s. That is a PR-content failure the gate exists to catch, and its diagnostics were already applied (report line 1571).
- **`BREAK_GLASS` / `CONTEXT_BUDGET_WARN`:** 0 and 0, so no policy or prompt-size pressure.
- **Semble fallbacks:** all 32 are `contract-test` in CI (healthy and expected); runtime fallbacks are 0.
- **Serena:** probe ok / failed / skipped are all 0; it is not rolled out.

## AI Memory Health

`AI_MEMORY_TELEMETRY` was found in 8 sampled runs.

| Run | Repo / family | ops | retrieve | hit | est. tokens | keyword | duration_ms | push retries (non-FF) |
|---|---|---|---|---|---|---|---|---|
| 52199404477 | coding-workflows / review_autofix | 6 | 1 | yes | 1,400 | llm | 33,195 | max 2 (4) |
| 52202838730 | coding-workflows / review_autofix | 6 | 1 | yes | 1,400 | llm | 30,971 | max 1 (1) |
| 52207924904 | coding-workflows / implement | 8 | 1 | yes | 1,599 | plain | 30,733 | max 2 (6) |
| 52203458974 | tele-funtoken / review_autofix | 6 | 1 | **no** (0 records) | 195 | llm | 0 (field not emitted; consumer on frozen stable) | 0 |
| 52213703834, 52210249133, 52202803434 (tele), 52217918625 (binance) | orchestrate_poll | 2 each | 0 | – | – | – | – | 0 |

- **Hit rate:** 3 of 4 retrieves (75%). Average estimated tokens: 1,149. `token_budget` is not carried in the collector summary.
- **Keyword method:** llm 3, plain 1, none 0.
- **Health flags:** `fail_open` 0, `enabled:false` 0, unavailable 0. `push_retries_max` is 2, with 11 non-fast-forward retries in total, which is benign.
- **Flagged retrieve with 0 records:** 52203458974 (tele-funtoken PR #7162).
- **Main concern:** retrieve latency of about 31 s; see S1.
- Finding check: new — same item as S1 (collector `retrieve_select_duration_ms_max`).

## GH API Call Audit

| Run | Job | Remaining | Used / calls (paginated) | Hotspot |
|---|---|---|---|---|
| fbc_shutdown poll 52221097837 | poll | 4,005 (lowest) | 69 / 42 (4) | `standalone_stall_recovery:16` (38%), `unblock_scan:8` |
| coding-workflows sweep 52220954469 | sweep | 4,273 | 53 / 46 (15; 22 pages) | `sweep_enumerate:17`, `sweep_final_ci:13`, `sweep_ci_cancelled_rerun:8` |
| multi-user review 52221821481 | post-merge-validate-dispatch | 4,006 | 4 / 1 | – |
| coding-workflows review 52221740676 / 52221705795 | post-merge-validate-dispatch | 4,116 / 4,135 | 8 / 1 ; 1 / 1 | – |

- There were no 429s and no secondary limits. Every recorded remaining budget is above `POLL_OPTIONAL_PAT_FLOOR=1500`.
- `standalone_stall_recovery` runs only on idle ticks, behind `gh_poll_optional_step_gate` (`orchestrate_poll.yml:2424-2428`, `2750`). Its 16 calls cannot be shown to be redundant without step logs, so no batching change is recommended.
- The one API-related fix this window is R2, which caps the heal reporter's rate-limit wait. Finding check: new — see R2.

## Prompt Cache & Memory System

- **Claude `claude_cache_hit_rate`:** 0.942 overall. By family: implement 0.976, security_audit 0.934, review_autofix 0.898, orchestrate 0.826. By repo: coding-workflows 0.948, tele-funtoken 0.890.
- **OpenRouter `cache_hit_rate`:** 0.818 (`cache_hit_rate_coverage` 1.0, 0 calls without usage data).
- **Lowest run:** 52202838730 at 0.762 (927,034 cache-write vs 2,973,355 cache-read tokens). That run also logged a reviewer `timeout: 1`, and a retried reviewer re-writing its prefix is the likely cause (inference).
- **Budget pressure:** `CONTEXT_BUDGET_WARN` count is 0, so prompt growth is not eroding cache value.
- **Memory:** retrieval effectiveness is covered under AI Memory Health (75% hit, about 1.1K tokens).
- No new cache recommendation: prompt-cache layout and instrumentation were decided earlier (report lines 874 and 2287), and this window shows no regression.

## Orchestrator Health

**Indicators observed:**
- **Promote cycle** (52221040813): `PROMOTE_CYCLE_STABLE_LAG commits_behind=141 age_h=13`, `PROMOTE_CYCLE_PIN outcome=frozen`, `PROMOTE_CYCLE_PENDING_FIXES count=86`. The cycle-finish run 52207211433 failed without a class (R3). The follower 52221742819 shows `outcome=frozen age_secs=313`.
- **Sweep** (52220954469): 21 candidates, 1 dispatched, `skipped_active=14`, `skipped_merge_lease_wait=3`, a `PRIORITY_LANE_HOLD` on PR 12328 at 21 min, and `VERDICT_WAIT_SKIP pr=12202 reason=final_ci_merge_pending`.
- **Wedged queued run:** `AUTOFIX_SWEEP_STALE_QUEUED run_id=47900652161 queued_age_minutes=29312`. The guard stops it from suppressing dispatch, and GitHub refuses to cancel such runs (`scripts/review_autofix_sweep_reaper.sh:11-32`).
- **Pollers:** 113 runs, 0 failed, 11 cancelled, p50 588 s / p95 1,803 s. Consumer ticks run up to 2,596 s (tele 52213703834). The fbc poll waited about 6m23s for `do-runner-4gb`.
- **Issue fan-out:** clarify, plan, implement and orchestrate-clarify-respond each logged a skipped run for issues 12286, 12202 and 10858 (e.g. 52222266937 / 52222267019 / 52222266871). That pattern was decided earlier (issue-comment router, skipped-run events).

**Actions:**
- R3 makes the cycle-finish failure reason visible. Finding check: new — see R3.

**Indicators to track:** `PROMOTE_CYCLE_PENDING_FIXES` count, `commits_behind`, the new collector promote and env-gap classes, `skipped_active` in the sweep, and the number of heal-report timeouts after R2.

## Pipeline Flow Bottlenecks

- **Queueing:**
  - A post-merge fan-out from the v1.50.1 updater merges (04:05–04:10) waited for runners: about 94–157 s each, e.g. multi-user 52221821213 at 157 s and fun-token 52221888133 at about 120 s.
  - Runner-wait p50 by family: review_autofix 101 s, issue_pr_status 107 s, promote 98 s.
  - CI p95 wait is 86 s.
- **Compute:**
  - CI p50 501 s / p95 6,431 s.
  - review_autofix p50 468 s / p95 3,641 s. The pre-push gate took 948 s of a 3,292 s job in 52199404477.
  - implement 52207924904 ran 7,105 s with a repair turn.
- **Retry:** 5 of the 8 slowest CI runs are attempt 2 (52196704168, 52197331252, 52196059106, 52196605598, 52204774307). Cancellation provenance and CI re-sharding were decided earlier.
- **Merge/conflict:** 52199404477 committed but never pushed (R1).
- **Fixes, ordered by end-to-end impact:**
  1. R1, which removes mis-routed heal work on review failures. Finding check: new — see R1.
  2. R2, which frees about 10 runner-minutes per failed phase. Finding check: new — see R2.
  3. S1, the memory-latency split. Finding check: new — see S1.
  4. S2, fewer updater-merge jobs. Finding check: new — see S2.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs:** 1,000 (truncated): 354 success, 5 failed (0.5%), 31 cancelled, 610 other. p50 6 s / p95 2,191 s.
- **Top bottlenecks:** CI delta runs of 6,000–7,500 s, review p95 3,641 s.
- **Failures:** all 5 in the window (R1, R2, R3, plus a PR-content parity failure).
- **Cost:** $34.41 Claude. Implement 52207924904 cost $16.17, review 52199404477 $10.38.
- **Top actions:**
  1. R1. Finding check: new — see R1.
  2. R3. Finding check: new — see R3.
  3. R2. Finding check: new — see R2.

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs:** 166: 64 success, 0 failed, 5 cancelled, 97 other. p50 8 s / p95 1,226 s.
- **Cost and bottlenecks:** $5.86 Claude (review 52203458974 at $4.89, memory retrieve with 0 hits). Poller ticks up to 2,596 s.
- **Top actions:**
  1. S1, so memory misses and latency become measurable once the consumer moves off the frozen stable. Finding check: new — see S1.
  2. R2, since its implement/plan/clarify heal-report jobs use the same reporter. Finding check: new — see R2.
  3. No third action is warranted by this window.

### shubhodeep1/fun-token-multi-chain
- **Runs:** 44: 30 success, 0 failed, 14 other. p50 130 s / p95 1,048 s.
- **Bottleneck:** runner queue of about 100–120 s on post-merge jobs (52221888133, 52221888074).
- **Top actions:**
  1. S2. Finding check: new — see S2; 52221888133 is a no-op status sync for PR #1192.

### shubhodeep1/multi-user-ai-agent
- **Runs:** 37: 31 success, 0 failed, 6 other. p50 144 s / p95 876 s.
- **Bottleneck:** do-runner pickup of 94–157 s (52221821213, 52221821266, 52221555781).
- **Top actions:**
  1. S2. Finding check: new — see S2; 52221821266 is a no-op status sync for PR #404.

### shubhodeep1/binance-blessings
- **Runs:** 22: 21 success, 1 cancelled, 0 failed. p50 625 s / p95 1,437 s. Poller tick 52217918625 ran 1,856 s.
- **Top actions:**
  1. R2, which applies to its heal-report jobs. Finding check: new — see R2; no binance run in this window shows the timeout.

### shubhodeep1/bitsafe.io
- **Runs:** 23: all success. p50 276 s / p95 921 s. The update-wrappers run 52221146722 waited about 113 s for a runner.
- **Top actions:**
  1. S2. Finding check: new — see S2; no bitsafe status-sync run is in this window.

### shubhodeep1/mongo-explorer
- **Runs:** 26: 22 success, 4 other, 0 failed. p50 146 s / p95 757 s. Update-wrappers run 52221530391 waited about 104 s.
- **Top actions:**
  1. S2. Finding check: new — see S2; no mongo-explorer status-sync run is in this window.

### shubhodeep1/fbc_shutdown
- **Runs:** 29: 25 success, 4 other, 0 failed. p50 137 s / p95 682 s.
- **Bottleneck:** poll 52221097837 waited about 6m23s for `do-runner-4gb`, and `standalone_stall_recovery` made 16 calls.
- **Top actions:**
  1. S2. Finding check: new — see S2; update-wrappers run 52221422816 is in this window, the later status sync is not.

## Metrics Appendix

**Runs**

| Repo | Runs | Success | Fail (rate) | Cancelled | Other | p50 / p95 (s) |
|---|---|---|---|---|---|---|
| coding-workflows (truncated) | 1,000 | 354 | 5 (0.50%) | 31 | 610 | 6 / 2,191 |
| tele-funtoken-msg-scoring | 166 | 64 | 0 | 5 | 97 | 8 / 1,226 |
| fun-token-multi-chain | 44 | 30 | 0 | 0 | 14 | 130 / 1,048 |
| multi-user-ai-agent | 37 | 31 | 0 | 0 | 6 | 144 / 876 |
| fbc_shutdown | 29 | 25 | 0 | 0 | 4 | 137 / 682 |
| mongo-explorer | 26 | 22 | 0 | 0 | 4 | 146 / 757 |
| bitsafe.io | 23 | 23 | 0 | 0 | 0 | 276 / 921 |
| binance-blessings | 22 | 21 | 0 | 1 | 0 | 625 / 1,437 |
| **Total** | 1,347 | 570 | 5 (0.37%; 0.82% excl. other) | 37 | 735 | 9 / 1,772 |

**Failing families:** runner_env_gap_check 1 of 4, promote_main_to_stable 1 of 3, ci 1 of 83, implement 1 of 92, review_autofix 1 of 134.

**Tokens, cache and telemetry**

| Metric | Value |
|---|---|
| Claude calls / turns / cost | 27 / 392 / $40.27 |
| Claude input / output / cache read / cache write | 630 / 372,319 / 54,137,989 / 3,317,056 |
| `claude_cache_hit_rate` | 0.942 (coding-workflows 0.948, tele-funtoken 0.890) |
| OpenRouter calls (usage available / unavailable) | 13 (13 / 0) |
| OpenRouter prompt / completion / total | 1,073,318 / 123,471 / 13,041,984 |
| OpenRouter cache read / write | 10,564,291 / 1,280,904 |
| `cache_hit_rate` / coverage | 0.817764 / 1.0 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms`, all (120 samples) | 15,000 / 7,247,560 |
| Same, review_autofix (11 samples) | 193,000 / 5,195,300 |
| Same, ci (14 samples) | 5,786,000 / 7,472,400 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Runner slots: orchestrate_poll / review_autofix / issue_pr_status / ci | 6,980 s, 33 jobs / 3,511 s, 14 / 1,054 s, 4 / 933 s, 84 |
| Runner wait p50/p95: review_autofix / issue_pr_status / ci | 101/122 s; 107/125 s; 9/86 s |
| Reviewer findings | 134 review runs, 3 with lines. Opus 9 raised (2 lone, both accepted); Sonnet 7; gpt-6-luna 3; glm 5 (all shared) |
| AI memory (sampled) | 4 retrieves, 3 hits (75%); about 1,149 average tokens; llm 3 / plain 1 / none 0; `fail_open` 0; `push_retries_max` 2 |

**GH API:** lowest remaining 4,005 (fbc poll 52221097837). Largest job: sweep 52220954469 with 46 calls (pat 38, github_token 8). No 429s or secondary limits.

**Semble and Serena**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 3 / 137,830 (about 45.9 KB per query). coding-workflows 2 / 84,632; tele-funtoken 1 / 53,198 |
| Bootstraps (failed / unused) / total ms | 3 (0 / 0) / 129,862 (about 43.3 s average) |
| Sources / static-duplicate bytes / echo lines dropped | 22 / 0 / 0 |
| Fallbacks: total / contract-test / runtime / excluding disabled | 32 / 32 (all CI) / 0 / 0 |
| Serena queries / response bytes / tool calls / fallbacks | 0 / 0 / 0 / 0 |

**MCP availability per target**

| Target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| serena (all workflows) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count |
|---|---|
| new | 5 (R1, R2/C1, R3, S1/M1, S2) |
| recurring | 0 |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 2: the wedged queued run 47900652161 (stale guard plus opt-in reaper; GitHub refuses the cancel), and CI quick parity diagnostics (report line 1571) |
| dropped: previously decided | 7: CI re-sharding/queue; cancellation provenance and CI attempt-2 reruns; Semble bootstrap/index cache; poller `SEMBLE_AVAILABLE=false`; issue-event fan-out / skipped-run events; prompt-cache layout and instrumentation; poller tick summary |

**Data gaps**
- The run-logs directory was not mounted, so no step logs were read. Causes stated for R1's failing command and R2's 609 s wait are inferences.
- coding-workflows is truncated at the 1,000-run page limit.
- The processing report was readable through its 2026-12-26 entries. The 12-27 and 12-28 docs have no verdicts yet.
- Successful runs were sampled at 7%.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 3 of 134 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 3 | 9 | 2 | 0 | 2 |
| `anthropic/claude-sonnet-5.5` | 3 | 7 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 3 | 3 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 3 | 5 | 0 | 0 | 0 |
