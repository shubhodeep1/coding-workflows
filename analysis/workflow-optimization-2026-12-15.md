<!-- workflow-log-analysis: window_start=2026-12-14T00:20:47Z window_end=2026-12-15T00:41:54Z run=49431273283 -->
# Workflow optimization report: 2026-12-14 to 2026-12-15 window

## Executive Summary

- **Data gaps (read first).** Two repositories hit the 1,000-run page limit, so only part of their runs are listed: shubhodeep1/tele-funtoken-msg-scoring and shubhodeep1/coding-workflows. No repository failed. The run-logs directory (`/home/runner/work/_temp/workflow-log-output`) does not exist in this sandbox, so I could not read any deep-dive log. Every finding below comes from the `analysis_context.json` run rows, the `log_summary` texts and the current repository code. Six tele-funtoken log downloads returned HTTP 404 (49418438401 … 49359835364). `insufficient_data` is false. Confidence: high.
- **Reliability 1: one PR failed the conflict resolver five times in a row, and the run rows cannot say why the park did not stop it.** All five runs are `Internal: AI Review & Autofix [pr:11046]`:
  - 49372474322, 49380806732, 49387661925, 49394298758 and 49403511920, between 19:26Z and 22:00Z;
  - each ended `RESOLVER_TERMINAL exit_class=provenance attempts=1 rc=1`;
  - together they cost $3.71 of Claude spend and 9,739 s of runner time.

  The provenance park (`_resolver_provenance_park`, `scripts/review_conflict_resolve.sh:4028`) is meant to stop further model calls on the same head. The run row does not record whether a park happened or whether the head was the same. Adding two tokens to `RESOLVER_TERMINAL` would answer the question that the 11-28 "same-head breaker" rejection was waiting on. Confidence: medium.
- **Reliability 2: 6 of the 21 failures that actually ran (29%) are still unclassified.**
  - Five runs failed at `review / codex-agent` › `Run reviewer models`: 49319606504 (attempt 2, still failed, $3.21), 49376597758, 49387221514, 49417398657 and 49307831365.
  - Implement run 49366819365 (issue 11292) made 2 Claude calls with 0 tokens in 3.5 s. That is the same signature as issue 11234 in the 12-14 report.
  - `REVIEWER_ATTEMPT_RESULT … failure_class=` and `CLAUDE_POOL run … outcome= reason=` are already logged, but the collector parses neither line.

  Confidence: high.
- **Reliability 3 / AI Memory: telemetry is still lost between the parser and the run row.**
  - `semble_fallback_reasons` is computed but is missing from `RUN_COST_TELEMETRY_FIELDS` (`scripts/cost_audit.py:235-289`). The 19 runtime Semble fallbacks in the implement family (14 in 49369603994 alone) therefore have no recorded cause.
  - AI-memory `fail_open` is counted without the operation that failed open. Both tele implement runs show `fail_open=4` (49303947464, 49369603994).

  Confidence: high.
- **GH API: one unnamed step makes 83% of the sweep's calls.** In sweep 49425056648, `GH_PAT_STEP_CALLS top=__run_6:141` accounts for 141 of 170 calls. The 12-14 report saw the same step at 128 of 158. By id-less run-step order, `__run_6` is "Ensure the final CI run on reviewed PR heads"; that mapping is an inference. There are no 429s, and the lowest `remaining` was 3,970. Confidence: medium.
- **No speed or cost recommendation passes the findings check.**
  - CI waits for runners for most of its time: CI runner wait is p50 5,551 s, and CI holds 84.4% of the measured runner slot-seconds.
  - The matching fixes were decided earlier (see Speed Optimizations).
  - Claude spend was $59.50 across 51 calls. $11.46 of it (19%) went to runs that failed.

## Speed Optimizations

No speed recommendation passes the findings check this window.

- **Critical path (context).** Runner queueing dominates, not compute.
  - `runner_wait_by_family.ci` has p50 5,551 s and p95 5,714 s over 4 runs.
  - CI uses 154,638 of the 183,255 measured runner slot-seconds (84.4%). That is 204 jobs in 4 runs, about 51 jobs per run.
  - The slowest CI runs took 10,605 s (49307560243), 10,201 s (49394993355) and 9,823 s (49400066795). All three succeeded.
  - The three failed coding-workflows CI runs took 7,531 s (49338250253, `tests-system-python (0)` › `System-Python test shard`), 7,063 s (49336800990, `orchestrate-poll (0)` › unit tests) and 6,365 s (49348695552, `tests-system-python (25)` › `Fetch base commits for the shallow checkout (system Python)`).
  - The failure in 49348695552 is at a fetch step, which may mean infrastructure. Its log was `not_selected`, so I could not check whether `ci_cancelled_rerun.py`'s `checkout_fetch` class covers it.
- **Queueing is spreading account-wide.** Per the `log_summary` texts:
  - Workflow-integrity run 49426844238 queued for about 13 minutes of its 806 s.
  - Ref-pinning run 49426842946 waited about 10 minutes of 629 s.
  - Fun-token review gate 49426844252 waited about 600 s.
  - `heal-pr-reconcile` 49426472592 waited about 7.5 minutes and then did nothing (`WORKFLOW_HEAL_PR_RECONCILE noop reason=no_heal_issue`).
- **Dropped candidates (previously decided).**
  - The CI lane split was rejected at report line 2301, and queue-time separation was rejected as measurement-only.
  - The issue-comment router, which would remove the skipped-run fan-out described in Orchestrator Health, was rejected as broader control-plane work (12-11 S2, line 2390).
  - This window brings no evidence that answers either reason.

## Cost Optimizations

No standalone cost recommendation passes the findings check. The cost lever this window is part of Reliability 1 (stopping repeat resolver calls).

- **Spend.** Claude cost $59.50 across 51 calls:

  | Family | Cost | Calls |
  |---|---|---|
  | review_autofix | $35.47 | 34 |
  | implement | $19.34 | 12 |
  | plan | $2.65 | 2 |
  | unblock_judge_dispatch | $1.07 | 2 |
  | orchestrate_clarify_respond | $0.97 | 1 |

  - By repository: tele-funtoken $34.86, fun-token $16.81, coding-workflows $7.83.
  - OpenRouter: 27 calls, 2,431,647 prompt tokens, 206,440 completion tokens, 74,973,083 cache-read tokens.
- **Largest runs.**
  - tele-funtoken AI Implement 49369603994: $12.24 (3 calls, 90,489 output tokens, 6,731 s).
  - fun-token AI Review 49426844252: $8.64.
  - tele AI Review 49334339275: $6.92.
  - tele AI Implement 49303947464: $6.00.
- **Spend on failed runs: $11.46 (19%).**
  - The PR 11046 resolver loop: $3.71.
  - Reviewer-model failures: 49319606504 $3.21, 49387221514 $2.00, 49376597758 $1.45, 49417398657 $1.09.
  - 49319606504 was already a second attempt (`run_attempt: 2`), so the rerun bought nothing.
- **Semble.**
  - 19 queries and 484,028 bytes (about 25.5 KB each), with 103 sources and `static_dup_bytes` = 0.
  - 17 bootstraps took 367,387 ms in total (about 21.6 s each), with 0 failed and 0 unused.
  - Against roughly 90k OpenRouter prompt tokens per call (2,431,647 / 27), one query adds about 6.4k tokens. That is an inference, assuming 4 bytes per token. Semble is not noisy and not duplicated.
- **Serena.** No `SERENA_*` lines and no probes, so there is no Serena cost signal.
- **Budget signals.** `CONTEXT_BUDGET_WARN` = 0 and `BREAK_GLASS` = 0, so there is no prompt-size pressure.

## Reliability Improvements

**R1 — Record the park outcome and the prior same-head failure count on `RESOLVER_TERMINAL`** (largest repeat-failure stream)

- **Evidence.**
  - Five consecutive `review / codex-agent` › `Run Codex resolver, validate, stage, commit` failures on coding-workflows PR 11046: 49372474322 (1,616 s), 49380806732 (1,657 s), 49387661925 (1,796 s), 49394298758 (2,094 s) and 49403511920 (2,576 s).
  - Every one has `resolver_terminal: exit_class=provenance attempts=1 rc=1 fp_violations=0 markers=0`.
  - Each run made one Claude call ($0.46–$0.96) and no OpenRouter calls, so the resolver model itself ran every time.
  - The PR passed at 23:22Z (49418661868).
- **Root cause (missing observation).** `_resolver_provenance_park` writes `AUTOFIX_FAILURE_REASON=conflict_resolver_provenance_rejected`. Its comment says the next run on that head "calls no model". The run row cannot tell two cases apart:
  - each run met a new head or merged base, so the park correctly did not apply; or
  - the gate's identical-failure cap missed the same head.

  The `RESOLVER_PROVENANCE_PARK … head= base= reason=` line exists but is not parsed. The `RESOLVER_TERMINAL` emitter (`:503-546`) carries neither the park nor `GATE_FINGERPRINT_CAP_COUNT`, which is already in the resolver's environment (`:4108`).
- **Exact change.** Add two tail tokens. The collector's `RESOLVER_TERMINAL_LINE` already accepts up to 8 tail pairs (`scripts/collect_workflow_logs.py:171-180`).

  ```bash
  # scripts/review_conflict_resolve.sh, near the RESOLVER_TERMINAL_EXIT_CLASS defaults
  RESOLVER_TERMINAL_PARK="none"
  # in _resolver_provenance_park, after _pp_reason is validated
  case "${_pp_reason}" in combined_*) RESOLVER_TERMINAL_PARK="combined" ;; *) RESOLVER_TERMINAL_PARK="foreign_hunks" ;; esac
  # in _resolver_terminal_emit_record, before printf
  _rt_park="${RESOLVER_TERMINAL_PARK:-none}"; case "${_rt_park}" in none|foreign_hunks|combined) ;; *) _rt_park="none" ;; esac
  _rt_prior="${GATE_FINGERPRINT_CAP_COUNT:-}"; [[ "${_rt_prior}" =~ ^[0-9]{1,6}$ ]] || _rt_prior="unknown"
  # append to the format string:  park=%s prior_same_head=%s
  ```

  In the collector, add `park` (allowlist `none|foreign_hunks|combined`) and `prior_same_head` (an integer or `unknown`) to `RESOLVER_TERMINAL_TAIL_KEYS` and `RESOLVER_TERMINAL_TAIL_VALUES`.
- **Expected impact.** The next window will show, for each provenance failure, whether a same-head failure had been recorded before it.
  - If `prior_same_head ≥ 1` appears together with a Claude call, the 11-28 same-head breaker is justified. In this window that breaker would have saved up to $3.25 (4 of 5 runs) and about 8,100 s of runner time on PR 11046.
  - If every row shows 0, the base is moving, and the park is working as designed.
- **Rollback / fail-open.** The tokens are additive. An unset variable prints `none` or `unknown`. The emitter already runs in a subshell under `|| true`. Older collectors ignore unknown tail keys.
- Finding check: reopened — 2026-11-28-2 "R1 step 3 (same-head breaker)" was rejected as "Premature until `exit_class` data exists" (processing report line 2305). This window has 5 `exit_class=provenance` rows on PR 11046, and the parked-head check in `review_autofix_step_evaluate_gate.sh:1276` is still head-keyed with no row-level outcome.

**R2 — Parse `REVIEWER_ATTEMPT_RESULT` and `CLAUDE_POOL run` lines into run rows**

- **Evidence.**
  - Five `review / codex-agent` › `Run reviewer models` failures:
    - tele-funtoken 49319606504 (3,190 s, attempt 2), 49417398657 (618 s) and 49307831365 (731 s, not selected);
    - fun-token 49376597758 (1,053 s) and 49387221514 (730 s).
  - Implement 49366819365 (`Internal: AI Implement [issue:11292]`, `Run Codex implementation`) made `claude_calls=2` with 0 tokens in 3,475 ms.
  - None of these rows carries a failure class.
- **Root cause.** The emitters exist (`scripts/review_run_reviewers.sh:4406` and `scripts/ai_engine.sh:1185`). `collect_workflow_logs.py` has no parser for either line. I searched for both prefixes and found 0 matches.
- **Exact change.**
  - Add `REVIEWER_ATTEMPT_LINE` and `CLAUDE_POOL_RUN_LINE` regexes, anchored the same way as `RESOLVER_TERMINAL_LINE`.
  - Store a bounded per-run summary: `reviewer_attempts: {attempts, failure_class:{token:n}, wd_reason:{token:n}}` and `claude_pool_runs: {outcome:{token:n}, reason:{token:n}}`. Tokens must match `[a-z_]{1,32}` and be capped at 16 lines per run.
  - Pass both through `_normalized_run_view` the same way as `resolver_terminal`.
  - The change only reads logs that are already downloaded, so it adds no API calls.
- **Expected impact.** 6 of the 21 failures that ran (29%) get a cause. The rerun decision for runs like 49319606504 ($3.21 on a second attempt that failed again) can then key on the class.
- **Rollback / fail-open.** A line that does not match is skipped, and a missing summary leaves the row unchanged.
- Finding check: new — the 12-08 report (R2) and the 12-14 report (R2) proposed this, and neither has a verdict in `analysis/recommendation-processing-report.md`. Emission was applied as #8097 (line 1563); the parsing is still absent on this ref.

**R3 — Add `semble_fallback_reasons` to the per-run telemetry fields**

- **Evidence.** The implement family logged 19 runtime `SEMBLE_FALLBACK`s and 0 queries:
  - tele-funtoken 49369603994: 14;
  - tele-funtoken 49303947464: 2;
  - coding-workflows 49366819365: 1;
  - fun-token: 2.

  The run rows carry no reasons.
- **Root cause.** `parse_log` builds `semble_fallback_reasons` (`scripts/cost_audit.py:880`, `:1003`), but the field is not in `RUN_COST_TELEMETRY_FIELDS` (`:235-289`), so it is dropped before it reaches the run row.
- **Exact change.** Pass `semble_fallback_reasons` and `serena_fallback_reasons` into the per-run cost telemetry as dicts, outside the ordered scalar tuple. The tests pin the order from `wall_clock_p99_ms` onwards, so the new fields must not be inserted into that part of the tuple.
- **Expected impact.** It shows whether the tele fallbacks are `binary-unavailable` with a `cause=`, which the 12-11 C2 change added. It may also show that consumers still run stable `c4b4d6c` from before that change: the promote log in 49428916013 says stable is 54 commits behind.
- **Rollback / fail-open.** The field is additive. A missing value reads as an empty dict.
- Finding check: recurring — 12-11 R5 is recorded as applied (processing report line 2398), but this window's run rows still lack the field. `RUN_COST_TELEMETRY_FIELDS` on this ref does not contain it.

## AI Memory Health

- **Retrieves.** 15 runs carry an `ai_memory` summary with a retrieve.
  - 9 retrieves returned records: a 60% hit rate.
  - `estimated_tokens` totalled 11,684, about 779 per retrieve. The budget is not in the run rows.
  - `keyword_method` was `llm` 12 times and `plain` 3 times (implement runs 49366819365, 49303947464 and 49369603994).
- **Misses.** All 6 misses are consumer review runs:
  - tele: 49319606504, 49417398657, 49334339275 and 49415698969;
  - fun-token: 49376597758 and 49387221514.

  Each miss still cost 195–260 tokens. All 6 coding-workflows review retrieves hit.
- **Same memory for every failure.** The five PR 11046 failures each returned the same 1,388-token set. Retrieval brought back nothing that changed the outcome; this is an inference.
- **Other counters.** `fail_open` = 8 across 2 runs (49303947464 and 49369603994, 4 each, both tele implement). `disabled` = 0 and `unavailable` = 0. `push_retries_max` = 2 (49372474322, 49303947464).

**M1 — Record which AI-memory operation failed open**

- **Evidence.** 49303947464 and 49369603994 each logged `fail_open=4` out of 12 ops. The 12-14 report saw `fail_open=4` in 5 of 5 tele implement and validate runs.
- **Root cause.** The collector increments `summary["fail_open"]` without the op (`scripts/collect_workflow_logs.py:2572-2573`).
- **Exact change.** Add `fail_open_ops: {op: count}`, keyed by the already-validated `payload["op"]`, to the summary, `_copy_ai_memory` and the cleaner (`:521-546`).
- **Expected impact.** A recurring fail-open becomes a specific operation, such as `record-candidate` or `promote`, in one window.
- **Rollback / fail-open.** The field is additive, and old rows simply lack it.
- Finding check: new — 12-14 Reliability 4 has no verdict in the processing report, and the counter on this ref still has no op breakdown.

## GH API Call Audit

| Run | Workflow / job | Calls | Paginated | Remaining | Note |
|---|---|---|---|---|---|
| 49425056648 | review_autofix_sweep / sweep | 170 (pat 165, github_token 5) | 50 (52 pages) | 4,516 | `top=__run_6:141,__run_3:15,__run_4:6,__run_5:5,__run_7:2` |
| 49426844252 | fun-token review / codex-agent | 25 | 13 | 4,997 | `GH_PR_READ_CACHE hits=1 misses=4` |
| 49427586886 | tele review / codex-agent | 15 | 5 | 3,970 | `GH_PR_READ_CACHE hits=2 misses=3` |
| 49426472724 | post-merge-validate-dispatch | 0 | 0 | 4,111 | |
| 49426473536 | promote_candidate_follow | 1 permanent 404 | — | — | `promote-cycle-frozen` tag absent; not retried, as expected |

There were no 429s and no secondary rate limits.

**G1 — Give the sweep's final-CI step an `id:` so the call counter names it**

- **Evidence.** In 49425056648, `__run_6` made 141 of 170 calls (83%). In 49182242307 (12-14 report), `__run_6` made 128 of 158.
- **Which step `__run_6` is.** In `.github/workflows/review_autofix_sweep.yml`, the id-less `run:` steps in order are: budget start, counter install, enumerate, backfill, cancelled-rerun, "Ensure the final CI run on reviewed PR heads" (`:1298`), security holds and budget end. `__run_6` is therefore the final-CI sweep (`scripts/review_final_ci_sweep.sh`). That mapping is an inference from GitHub's `__run_N` naming of id-less steps.
  - Its main pass is capped at `FINAL_CI_SWEEP_MAX_PER_TICK=10` status reads.
  - So most of the 141 calls likely come from `_pr_ensure_final_ci` and the base-sync pass. That is also an inference.
- **Exact change.** Add `id: final_ci_sweep` under `- name: Ensure the final CI run on reviewed PR heads`. `GH_PAT_STEP_CALLS` uses `GITHUB_ACTION` (`scripts/gh_helpers.sh:1068`), so the hotspot will be named from then on. The change is additive (§10), adds about 25 bytes to the workflow (§24), and adds no job (§26).
- **Expected impact.** The 83% hotspot becomes attributable to one named step. After that, batching it against the enumerate step's PR snapshot can be scoped. I make no call-reduction claim until the next window confirms the mapping.
- Finding check: new — the 12-14 report's GH API finding has no verdict in the processing report, and the step still has no `id:` on this ref.

## Prompt Cache & Memory System

- **`cache_hit_rate`.**
  - OpenRouter: 0.937657, with coverage 1.0.
  - Claude: 0.926401 (62,189,128 read / 4,939,788 write / 876 input).
- **By family (Claude).** implement 0.963, review_autofix 0.898, plan 0.819, orchestrate_clarify_respond 0.778, unblock_judge_dispatch 0.216.
- **Unblock judge.** The low rate comes from single-turn judge calls. 49427960594 wrote 64,383 cache tokens and read 17,737. Its cost is small ($1.07 over 2 calls), and no fix passes the findings check.
- **Per run.** The lowest Claude rates on failed runs were fun-token 49376597758 at 0.768 (158,511 write) and the 11046 loop runs at 0.926–0.976. Repeated resolver prompts on PR 11046 read from cache well, so the waste there is the call itself, not cache misses (R1).
- **Budget signals.** `CONTEXT_BUDGET_WARN` = 0 and `BREAK_GLASS` = 0, so there is no prompt-growth pressure.
- **Memory retrieval.** See AI Memory Health. All 6 misses are consumer review runs, which suggests the consumer stores are sparse for review keywords; this is an inference.

## Orchestrator Health

- **Comment fan-out.** Each comment event on fun-token issue 1118 started clarify, plan, implement and clarify-respond together. There were six such events at 00:02:59, 00:06:14, 00:06:23, 00:11:10, 00:11:45 and 00:11:50. Most of the resulting runs were `skipped` 0–11 s runs.
  - Family totals for the window: clarify 179 of 205 runs `other` (skipped); plan 153 of 179; implement 155 of 178; clarify-respond 174 of 179.
  - The router fix was rejected earlier (12-11 S2), so this is listed only as an indicator.
- **Unblock judges.** All 79 runs succeeded. Holds seen:
  - #957: `hold=item_closed ref=945`;
  - #11134: `hold=pr_on_branch ref=11140@main`;
  - #5963: `hold=placeholder_retired`.
- **Promotion.**
  - `PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_age_hours=75` and `PROMOTE_CYCLE_PIN outcome=frozen candidate=07138a8…`.
  - Stable `c4b4d6c` is 54 commits behind, and consumers run `SCRIPT_REF=c4b4d6c`. Fixes merged to main therefore do not reach consumer runs until promotion.
  - `OPERATOR_STEP_RESOLVE issue=10858 outcome=unverified count=6`.
- **Conflict-resolver loop.** PR 11046 ran 5 provenance-terminal resolver runs in about 2.5 h (R1).
- **Indicators to track.**
  - `RESOLVER_TERMINAL` rows per PR with `exit_class=provenance` and `prior_same_head≥1` (after R1).
  - The skipped-run ratio per comment event.
  - `PROMOTE_CYCLE_RUNNER_WAIT_CHECK last_age_hours`.

## Pipeline Flow Bottlenecks

1. **Queueing (largest).** CI runner wait was p50 5,551 s. review_autofix wait was p50 93 s and p95 719 s. Consumer gates waited 4–13 minutes (see Speed Optimizations). The fix (lane split / runner pressure) was decided earlier.
2. **Retry and merge overhead.** The resolver provenance loop on PR 11046 (R1) took 9,739 s and $3.71. A tele-funtoken resolver failure (49327286791) and a `Detect merge conflicts` failure (49350279425) had no log.
3. **Review compute failures.** Five `Run reviewer models` failures had no class (R2).
4. **Implement.** One instant Claude failure (49366819365, R2). The tele implement runs are long: 49303947464 ran 8,739 s with `claude_duration_ms` 6,226,342, which is compute, not queueing.
5. **Validate.** binance 49212573800 (`AI Validate [tracking:0]`) failed at `Enforce validation outcome` in 226 s. Its log was not selected, so it has no `validation_summary`.

## Per-Repo Breakdown

### shubhodeep1/coding-workflows
- **Runs.** 1,000 runs (truncated), 10 failures. p50 14 s / p95 2,899 s.
- **Bottlenecks.** CI wall time of 6,000–10,600 s, dominated by runner wait.
- **Failures.** The PR 11046 resolver loop (5 runs), 3 CI failures, implement 49366819365, and `Detect merge conflicts` 49350279425.
- **Cost.** $7.83 of Claude spend.
- **Actions:**
  1. R1.
     - Finding check: reopened — processing report line 2305; PR 11046 runs 49372474322 … 49403511920.
  2. R2 (the implement part).
     - Finding check: new — 12-14 R2 has no verdict; 49366819365.
  3. G1.
     - Finding check: new — 12-14 GH API finding has no verdict; 49425056648 `__run_6:141`.

### shubhodeep1/tele-funtoken-msg-scoring
- **Runs.** 1,000 runs (truncated), 5 failures. p50 8 s / p95 985 s.
- **Cost.** It is the largest spender at $34.86. 49369603994 alone cost $12.24.
- **Failures.** 3 reviewer-model failures, 1 resolver failure, and the deploy monitor 49304524946.
- **Data gap.** Six log downloads returned 404.
- **Actions:**
  1. R2.
     - Finding check: new — 12-08/12-14 R2 have no verdict; 49319606504, 49417398657, 49307831365.
  2. R3.
     - Finding check: recurring — line 2398 is applied; 49369603994 has 14 runtime fallbacks with no reason.
  3. M1.
     - Finding check: new — 12-14 R4 has no verdict; 49303947464, 49369603994 `fail_open=4`.

### shubhodeep1/fun-token-multi-chain
- **Runs.** 533 runs, 2 failures, both reviewer-model failures (49376597758, 49387221514). p50 54 s / p95 990 s.
- **Cost.** $16.81.
- **Bottlenecks.** Gates queued for about 10 minutes (49426842946, 49426844252).
- **Actions:**
  1. R2.
     - Finding check: new — no verdict; 49376597758, 49387221514.

### shubhodeep1/fbc_shutdown
- **Runs.** 182 runs, 12 failures. All 12 are 0-second `tier1_*` runs (6 workflows × 2 bursts at 03:09Z and 03:13Z).
- **No in-repo action passes.** The consumer-side tier1 fix was rejected as outside this repository (line 2308).

### shubhodeep1/mongo-explorer
- **Runs.** 165 runs, 12 failures. All 12 are 0-second `tier1_*` runs (03:06Z and 03:10Z).
- **No in-repo action passes,** for the same reason as fbc_shutdown (line 2308).

### shubhodeep1/multi-user-ai-agent
- **Runs.** 164 runs, 3 failures: `npm Audit Gate` 49203218142 and 49202794723, and `Finalize Project 26` › `Verify Phase 3 parity` 49203218107.
- **No in-repo action.** These are repository-specific workflows outside the pipeline, and their logs were not selected.

### shubhodeep1/binance-blessings
- **Runs.** 341 runs, 1 failure: validate 49212573800 (`tracking:0`, no log).
- **No action passes the findings check.**

### shubhodeep1/bitsafe.io
- **Runs.** 165 runs, 0 failures. p95 459 s.
- **Bottleneck.** The poller 49426336162 waited about 108 s for a runner.
- **No action warranted.**

## Metrics Appendix

**Runs**

| Scope | Runs | Success | Failure | Cancelled | Other | Fail rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| All | 3,550 | 1,968 | 45 | 29 | 1,508 | 1.27% (0.59% excl. tier1) | 48 | 1,256 |
| coding-workflows | 1,000 | 485 | 10 | 18 | 487 | 1.0% | 14 | 2,899.1 |
| tele-funtoken-msg-scoring | 1,000 | 380 | 5 | 11 | 604 | 0.5% | 8 | 984.65 |
| fun-token-multi-chain | 533 | 296 | 2 | 0 | 235 | 0.38% | 54 | 990.4 |
| binance-blessings | 341 | 217 | 1 | 0 | 123 | 0.29% | 103 | 685 |
| fbc_shutdown | 182 | 153 | 12 | 0 | 17 | 6.6% | 128 | 381.95 |
| mongo-explorer | 165 | 142 | 12 | 0 | 11 | 7.3% | 142 | 423 |
| multi-user-ai-agent | 164 | 146 | 3 | 0 | 15 | 1.8% | 198 | 419.75 |
| bitsafe.io | 165 | 149 | 0 | 0 | 16 | 0% | 200 | 458.8 |

**Failing families**
- `tier1_*`: 24 out of 24
- review_autofix: 12 out of 442 (failure points: `Run Codex resolver…` 6, `Run reviewer models` 5, `Detect merge conflicts` 1)
- ci: 3 out of 103
- npm_audit_gate: 2 out of 2
- implement: 1 out of 178
- validate: 1 out of 7
- conditional_deploy_monitor: 1 out of 33
- finalize_project_26: 1 out of 1

**Tokens, cost and review telemetry**

| Metric | Value |
|---|---|
| Claude calls / cost | 51 / $59.50 (review_autofix $35.47, implement $19.34, plan $2.65, unblock_judge $1.07, clarify_respond $0.97) |
| Claude input / output / cache write / cache read | 876 / 443,218 / 4,939,788 / 62,189,128 |
| `claude_cache_hit_rate` | 0.926401 |
| `or_calls` (usage available / unavailable) | 27 (27 / 0) |
| OpenRouter prompt / completion / cache read / cache write / total | 2,431,647 / 206,440 / 74,973,083 / 2,553,170 / 80,164,340 |
| `cache_hit_rate` / `_usage_available` / `_coverage` | 0.937657 / 0.937657 / 1.0 |
| `codex_calls` / `codex_tokens_used` | 0 / 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (all, 119 samples) | 11,000 / 10,132,960 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (review_autofix, 18 samples) | 1,636,500 / 8,097,810 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` (ci, 11 samples) | 7,890,000 / 10,564,600 |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |
| Claude spend on failed runs | $11.46 (19%) |
| Reviewer findings (2 runs with lines) | gpt-6-luna raised 5, lone 4, all 4 lone rejected; claude-opus-5.5 raised 2, shared 2; glm-5.3-flash raised 2, shared 2 |

**Runner pressure**

| Family | Runner wait p50 / p95 (s) | Slot-seconds | Jobs |
|---|---|---|---|
| ci | 5,551 / 5,714 | 154,638 | 204 (4 runs) |
| review_autofix | 93 / 719 | 21,061 | 132 (14 runs) |
| orchestrate_poll | 0 / 0 | 6,030 | 45 (15 runs) |

**GH API summary.** The largest consumer was the sweep: 170 calls, 141 of them in `__run_6`. The lowest `remaining` was 3,970. There were 0 rate-limit events and 1 permanent 404 (an expected tag lookup).

**Semble / Serena**

| Metric | Value |
|---|---|
| `semble_query_calls` / `semble_query_bytes` | 19 / 484,028 (about 25.5 KB per query) |
| By repository (queries / bytes) | coding-workflows 6 / 134,631; tele-funtoken 9 / 240,399; fun-token 4 / 108,998 |
| `semble_sources_total` / `static_dup_bytes` / `echo_lines_dropped` | 103 / 0 / 0 |
| `semble_bootstraps` / failed / unused / total ms | 17 / 0 / 0 / 367,387 |
| `semble_fallbacks` (contract-test / runtime) | 55 (36 / 19). Contract-test: 9 CI runs × 4. Runtime: implement 19 (tele 16, fun-token 2, coding-workflows 1) |
| Serena query / fallback / response bytes / tool calls / ms | 0 / 0 / 0 / 0 / 0 |

| MCP target | probe_ok | probe_failed | probe_skipped |
|---|---|---|---|
| Serena (all targets) | 0 | 0 | 0 |

Other MCP servers observed: none.

**Findings check**

| Status | Count |
|---|---|
| new | 3 (R2, M1, G1) |
| recurring | 1 (R3) |
| reopened | 1 (R1) |
| unverified | 0 |
| dropped: already fixed on this ref | 0 |
| dropped: previously decided | 5 (CI lane split / queue separation; issue-comment router 12-11 S2; tier1 consumer fix 11-28 R3; zero-second log-selection reorder, already-implemented in part at line 1541 with no slot loss to tier1 this window; poller `SEMBLE_AVAILABLE=false` under lazy mode) |

**Data gaps**
- The run-logs directory is missing, so I read no deep-dive excerpts.
- 6 tele-funtoken log archives returned 404. Their family is not in the run rows.
- These failures were `not_selected`: 49336800990, 49348695552, 49327286791, 49350279425, 49307831365, 49304524946, 49212573800, 49203218107, 49203218142 and 49202794723.
- Two repositories were truncated at 1,000 runs.
- `analysis/recommendation-processing-report.md` was readable. It has no verdicts for the 12-08 or 12-14 reports.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 2 of 442 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 2 | 2 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 2 | 5 | 4 | 4 | 0 |
| `z-ai/glm-5.3-flash` | 2 | 2 | 0 | 0 | 0 |
