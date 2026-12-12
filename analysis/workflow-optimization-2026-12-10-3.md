<!-- workflow-log-analysis: window_start=2026-12-10T07:29:40Z window_end=2026-12-10T12:56:21Z run=48550749895 -->
## Executive Summary

- **Data gap: deep-dive logs were not available.** The run-logs directory `/home/runner/work/_temp/workflow-log-output` does not exist in this sandbox, so no `errors/`, `slow/` or `recent/` excerpt could be read. Every finding below rests on `analysis_context.json`, the current repository code and `analysis/recommendation-processing-report.md`. `coverage.repositories_failed` and `repositories_truncated` are both empty, so all 8 repositories are covered at row level. `insufficient_data` is false.
- **The review gate fails with no logged cause (highest reliability impact, medium confidence).** 6 of the 11 review_autofix failures (55%) stop at `review / gate` → `Evaluate review gate` with $0 model spend:
  - tele-funtoken-msg-scoring: 48500880803, 48520353029, 48530674391, 48531092301
  - fun-token-multi-chain: 48522547225, 48532296773

  `scripts/review_autofix_step_evaluate_gate.sh` runs under `set -euo pipefail`, and its only explicit error line is `AUTOFIX_GATE_PR_READ_FAILED` (line 149). Any other abort leaves no reason. Adding an ERR-trap reason line costs nothing and makes these failures attributable (Reliability R1).
- **One run accounts for about 60% of Claude spend and cannot be attributed (high confidence on the outlier).** fun-token-multi-chain `AI Implement [issue:1088]` run 48497637525 cost **$51.87 of the window's $86.92**, from only 2.14M cache-read, 376k cache-write and 51.6k output tokens. coding-workflows run 48524802675 cost $5.93 for 4.6× more cache-read tokens. That is about $20.2 per million tokens against $0.58, roughly 35× higher. `scripts/cost_audit.py` parses per-model `modelUsage` into `claude_models`, but `RUN_COST_TELEMETRY_FIELDS` (line 209) carries only scalar fields, so the run rows cannot show which model priced it (Cost C1).
- **Claude prompt-cache efficiency is not measured (high confidence).** `compute_cache_hit_rate` (`scripts/cost_audit.py:473`) reads only `or_*` fields. Claude is now the dominant engine: 31 calls and $86.92, with a computed cache-read share of 90.7% (34.52M read / 38.08M total). Yet fun-token-multi-chain reports `cache_hit_rate: null`. An additive `claude_cache_hit_rate` field closes this gap (Prompt Cache P1).
- **Semble never answers a query in implement runs (medium confidence).** Implement runs fall back every time: 5 of 5 runtime fallbacks, 0 `SEMBLE_QUERY`, 0 `SEMBLE_BOOTSTRAP`. Review runs succeed every time: 8 of 8 queries, 315,749 bytes, 0 fallbacks. Several `return 1` paths in `semble_ensure_ready` log nothing, so the real cause can surface under a generic reason (Reliability R2).
- **No AI-memory telemetry reached the run rows (medium confidence).** None of the 41 runs with log telemetry carries an `ai_memory` field, even though that collector path was applied on 2026-11-28 (M1). Emission still needs verifying (AI Memory M1).

## Speed Optimizations

No new speed recommendation passes the findings check this window. Evidence and why each candidate was dropped:

- **Runner queueing is the dominant latency** (`summary.runner_wait_by_family`):

  | Family | p50 runner wait | p95 runner wait | Runs sampled |
  |---|---|---|---|
  | review_autofix | 478 s | 1,410 s | 12 |
  | ci | 227 s | 5,539 s | 3 |
  | implement | 109 s | 1,143 s | 5 |

  The heal-intake `log_summary` for run 48550047910 quotes "All GitHub-hosted runners with label [ubuntu-26.04] are busy"; that run waited about 85 s of its 115 s total. Runner-wait fields were applied in 11-28-2 F1, and further queue-time asks were rejected in 12-02-2 ("decided earlier"). CI fan-out is already bounded: 32 `system-python-shard` legs with `max-parallel: ${{ … || '16' }}` at `ci.yml:3215`, plus a concurrency group at `ci.yml:133`. Dropped: previously decided.
- **The two slow implement precheck failures are queue time, not compute.** Runs 48499757708 (1,914 s) and 48500664360 (1,453 s) fail at `Precheck approval phase label`. Implement's runner-wait p95 is 1,143 s. The 2026-09-20-2 verdict already places the precheck before installation. Dropped: already fixed on this ref.
- **Lazy Semble bootstrap takes about 22.3 s per review run** (178,289 ms over 8 bootstraps), about 2% of review p50 (985 s). Caching the index was rejected as unsafe deserialization (11-28-2 S1, 12-02-2 Speed 2). Dropped: previously decided.
- **The 5,340 s reviewer failure** (tele-funtoken 48502713203, `Run reviewer models`, no Claude or OpenRouter usage parsed) looks like a hang or straggler. The quorum/straggler change was rejected on 09-18 (Speed 2), because `REVIEWER_MAX_STEPS` and the size tiers already bound stragglers, and the missing logs leave nothing that answers that reason. Dropped: previously decided.

## Cost Optimizations

**C1 (rank 1). Attribute Claude cost per model in run rows.**
- **Evidence:** fun-token-multi-chain run 48497637525 (`implement`) cost `claude_cost_usd` 51.871765 across 3 calls, with 2,136,733 cache-read, 375,612 cache-write, 51,620 output and 28 input tokens. For comparison:

  | Run | Repo | Calls | Cache read | Cost |
  |---|---|---|---|---|
  | 48524802675 (implement) | coding-workflows | 4 | 9,896,860 | $5.93 |
  | 48507760224 (review) | tele-funtoken-msg-scoring | 4 | 10,226,972 | $6.72 |

  The outlier is 59.7% of window Claude spend and 85.7% of the implement family's $60.53.
- **Root cause (code-verified gap):** `parse_log` sums the result line's `total_cost_usd` (`scripts/cost_audit.py:863`) and builds a per-model `claude_models` breakdown from `modelUsage` (lines 864-875). `RUN_COST_TELEMETRY_FIELDS` (line 209) carries only scalar fields, so the collector's run rows never show which model or pricing tier produced the cost.
- **Inference:** the most likely cause is a different, more expensive model or pricing tier on that consumer's implement path, or a cumulative `total_cost_usd` that is counted more than once. The data cannot tell these apart.
- **Exact change:** add a compact, additive `claude_model_costs` map (`model → {calls, cost_usd}`) to each run row's `cost_telemetry`. Derive it from the existing `claude_models` dict so no new log line is needed. Do not rename existing fields (§10).
- **Estimated savings:** none directly. It makes about 60% of this window's Claude spend attributable. If the cause is a model-selection misconfiguration, fixing it on that consumer saves about $45 per similar run (assuming a $5.93-like baseline).
- **Quality risk:** none; this is telemetry only.

Finding check: new — prior 11-28-2 C1 step 1 applied only scalar `claude_*` fields and recorded no verdict on a per-model breakdown; evidence is fun-token-multi-chain run 48497637525.

**C2 (rank 2). Restore Semble context to implement prompts.** See Reliability R2. Implement prompts currently get no Semble context: 5 of 5 implement runs fell back. Review queries average 39.5 KB (315,749 bytes / 8) with `static_dup_bytes_total` 0, so Semble adds unique context at under 1% of typical Claude prompt volume (about 1.5M cache-read tokens per review call). It is not adding noisy bytes.

Finding check: recurring — the prior 2026-10-08 Reliability #4 verdict (`SEMBLE_FALLBACK target= reason=`) was recorded already-implemented, yet the implement family still shows `semble_runtime_fallbacks` 5 and `semble_query_calls` 0 this window.

**Semble and Serena assessment (no change asked):**
- Serena is idle: 0 queries, fallbacks or probes, consistent with the `SERENA_ENABLED=false` defaults.
- The 20 `semble_contract_test_fallbacks` all come from CI test runs (4 each in 48522526268, 48519677987, 48504573952, 48511404633 and 48526688601). This is healthy contract-test noise that the parser already separates.
- `BREAK_GLASS` and `CONTEXT_BUDGET_WARN` counts are 0 across the 41 runs with telemetry, so there is no prompt-size or rubric pressure.
- Spend on failed runs:
  - Failed implement runs: $2.73, from runs 48515312511 ($0.68), 48535593978 ($1.27) and 48514642560 ($0.78).
  - Failed tele-funtoken reviewer runs: $3.30, from runs 48501403788 ($0.94), 48517931917 ($1.52) and 48545363401 ($0.84).

## Reliability Improvements

**R1 (rank 1). Log a reason when the review gate aborts.**
- **Failure evidence:** six `Evaluate review gate` failures, all with zero model spend:

  | Run | Repo | Created (UTC) | Duration |
  |---|---|---|---|
  | 48500880803 | tele-funtoken-msg-scoring | 08:02 | 490 s |
  | 48520353029 | tele-funtoken-msg-scoring | 10:00 | 778 s |
  | 48522547225 | fun-token-multi-chain | 10:12 | 145 s |
  | 48530674391 | tele-funtoken-msg-scoring | 10:59 | 856 s |
  | 48531092301 | tele-funtoken-msg-scoring | 11:01 | 741 s |
  | 48532296773 | fun-token-multi-chain | 11:08 | 150 s |

- **Root cause category:** diagnosability. The step body `scripts/review_autofix_step_evaluate_gate.sh` sets `set -euo pipefail` (line 10) and has exactly one explicit failure exit: `::error::AUTOFIX_GATE_PR_READ_FAILED pr= rc=` (lines 149-150). Any other failing command aborts silently.
- **Inference:** five of the six failures fall between 10:00 and 11:08 across two consumer repos that share the account. That fits a GH_PAT primary rate limit (`rc=75`, which also writes `REVIEW_GATE_RATE_LIMIT_MARKER`). If so, the failures are deliberate fail-loud behavior with a poller requeue. Logs are needed to confirm.
- **Exact fix:** add an echo-only ERR trap right after `set -euo pipefail`. It must not change exit behavior. Register the new prefix in an `agents.d/<issue>-gate-abort.md` fragment under `Stable log prefixes (contractual)` (§25). The gate script is loaded from the SHA-verified `.codex-head-gate-src` checkout, so consumers pick it up on the next stable release.

```bash
# scripts/review_autofix_step_evaluate_gate.sh, after `set -euo pipefail`
trap '_gate_abort_rc=$?; echo "::error::AUTOFIX_GATE_ABORT pr=${PR_NUMBER:-unknown} file=${BASH_SOURCE[0]##*/} line=${LINENO} rc=${_gate_abort_rc}"' ERR
```

- **Expected impact:** 6 of 11 review_autofix failures (55%) become attributable, either to the rate limit or to a code defect, within one window. The change has no runtime cost.
- **Rollback / fail-open:** the trap only echoes. Removing it restores today's behavior. ERR traps do not fire inside `||`, `if` or `&&` conditionals, so the script's existing fail-open branches stay silent.

Finding check: new — the processing report has no verdict on gate abort attribution (it records only `AUTOFIX_GATE_DET_SKIP_EVAL` and no-PR items); the cause is present at `scripts/review_autofix_step_evaluate_gate.sh:10,149`.

**R2 (rank 2). Find out why Semble always falls back in implement runs, and log the silent bootstrap exits.**
- **Failure evidence:**

  | Run | Repo | Semble runtime fallbacks | Semble queries | Bootstraps |
  |---|---|---|---|---|
  | 48515312511 | tele-funtoken-msg-scoring | 1 | 0 | 0 |
  | 48535593978 | tele-funtoken-msg-scoring | 1 | 0 | 0 |
  | 48497637525 | fun-token-multi-chain | 1 | 0 | 0 |
  | 48524802675 | coding-workflows | 2 | 0 | 0 |

  The implement family overall shows 5 fallbacks, 0 queries and 0 bootstraps. The review family shows 8 bootstraps, 0 failed, 0 unused and 8 queries.
- **Root cause category:** a rollout that fails open but is in practice broken, plus a diagnosability gap.
  - `implement.yml` defaults to `SEMBLE_BOOTSTRAP_MODE: lazy` (line 73), so Semble is bootstrapped only when a query runs.
  - `semble_ensure_ready` returns 1 without logging on several paths (`scripts/semble_helpers.sh` lines 227, 230, 236, 244, 252 and 255).
  - After those returns, `semble_query_block` logs a generic `reason=binary-unavailable` (line 330).
  - Zero `SEMBLE_BOOTSTRAP` lines in every implement run means none of the paths that log a bootstrap failure were reached (lines 280, 284 and 292). Inference: the cause is one of the silent paths, or `SEMBLE_ENABLED` / bootstrap mode not being set where implement queries.
- **Exact fix:** give each silent `return 1` a reason, emitted as `SEMBLE_BOOTSTRAP mode=lazy state=failed reason=<code>`. Use `state-unreadable` (line 230), `bootstrap-dir-unavailable` (236), `lock-open-failed` (244), `state-unreadable-after-lock` (252) and `tempfile-unavailable` (255). Make line 330 report `reason=disabled` when `SEMBLE_ENABLED != true` and `reason=bootstrap-not-lazy` when the eager path never ran. The parser already counts `semble_bootstraps_failed`, so no collector change is needed.

```bash
# scripts/semble_helpers.sh, semble_ensure_ready, example for line 230
[ "${state_status}" -ne 2 ] || { _semble_log_event "SEMBLE_BOOTSTRAP" "mode=lazy" "state=failed" "install_ms=0" "index_ms=0" "reason=state-unreadable"; return 1; }
```

- **Expected impact:** one window identifies the cause behind 100% of implement fallbacks. Fixing that cause gives implement the same retrieval context review already gets.
- **Rollback / fail-open:** these are log lines only. The fallback still returns 1, so legacy context paths keep working.

Finding check: recurring — the prior 2026-10-08 Reliability #4 verdict (per-target fallback reasons) was recorded already-implemented, yet this window shows 5 of 5 implement runs falling back with no bootstrap line, and current code still has unlogged exits at `scripts/semble_helpers.sh:227-255`.

**Observed but not raised (no code change passes the check):**
- **tele-funtoken `Run reviewer models` failures:** runs 48502713203, 48501403788, 48517931917 and 48545363401. Failure evidence capture already exists (`reviewers_stage_stderr.txt` / `AUTOFIX_FAILURE_FIRST_ERROR`, `review_autofix.yml:3435-3439`), and the cause needs the logs.
- **Issue 6334's two implement failures:** run 48515312511 failed at `Commit changes`, then run 48535593978 failed at `Preflight destructive-commit guard`. The guard is fail-closed by design.
- **The CI shard failure** in 48522526268 (`tests-system-python (21)`): first-failing-test logging was rejected on 10-08 (Speed #3).
- **The `Resolve trusted review support commit` failure** in 48516778930: its cause lines are already implemented (11-28-2), and it happened once; PR 10808's run 48516139081 succeeded.

## AI Memory Health

No `AI_MEMORY_TELEMETRY:` data is available this window. No run row in `analysis_context.json` carries an `ai_memory` summary. That includes orchestrate_poll runs that have log telemetry (48549364360, 48549326549, 48549310501, 48549299331) and every review and implement run with Claude calls. The retrieve hit rate, `estimated_tokens` against budget, `keyword_method` mix, `fail_open` and `enabled: false` counts cannot be computed.

**M1. Verify that AI-memory telemetry is emitted.**
- **Evidence:** 0 of 41 runs with telemetry carry `ai_memory`. The collector sets the field only when telemetry lines exist and drops it otherwise (`scripts/collect_workflow_logs.py:2425-2435`), so absence means no line was parsed.
- **Exact change:** first, grep the downloaded log archive of orchestrate_poll run 48549364360 for `^AI_MEMORY_TELEMETRY:`.
  - If lines are present, the defect is in collection or analysis-context assembly. Fix the copy path at `collect_workflow_logs.py:3228-3231`.
  - If none are present, the poller's memory retrieve is not emitting. Check the `scripts/ai_memory.py` `_emit_telemetry` call sites on the poller path.
- **Expected impact:** restores the memory hit-rate and fail-open visibility this section is meant to report.

Finding check: recurring — 11-28-2 M1 (`runs[].ai_memory` / `_copy_ai_memory`) was applied and 12-02-2 AI Memory 1 was recorded already-implemented, yet no run row in this window carries the field.

## GH API Call Audit

No GH API call counts, `GH_API_RETRY` lines or `GH_PAT_BUDGET` lines reached `analysis_context.json`, and the logs were unavailable. Per-workflow call volume therefore cannot be measured.

- **Inferred rate-limit signal:** five of the six gate failures in Reliability R1 cluster between 10:00 and 11:08 across two consumer repos that share the account's GH_PAT. If the R1 trap or the logs show `AUTOFIX_GATE_PR_READ_FAILED ... rc=75` with `REVIEW_GATE_RATE_LIMIT_MARKER outcome=written`, the gate is correctly failing loud and the poller requeue is doing its job. The pressure then comes from account-wide volume, not from the gate.
- **Event fan-out volume:** 841 of 1,542 runs (54.5%) ended as "other" (skipped). Examples are check_failure_triage (184 of 184), workflow_failure_heal (149 of 154) and the clarify, plan, implement and clarify-respond quads on tele-funtoken issue 6343 (bursts at 12:36:17, 12:44:51-52 and 12:46:21). Each skipped run still creates run events. Gating the phase workflows before dispatch was rejected (processing report lines 1380 and 1529: "job-level predicates already gate … Actions creates the run before evaluating them"). Dropped: previously decided.

There is no new GH API recommendation this window. Reliability R1 is the cheapest way to confirm or rule out rate-limit pressure on the gate.

## Prompt Cache & Memory System

**P1. Add a Claude-specific cache hit rate.**
- **Evidence:** `compute_cache_hit_rate` and `compute_cache_hit_rate_usage_available` (`scripts/cost_audit.py:473-506`) use only `or_*` fields. In this window:
  - OpenRouter: 12 calls, cache hit rate 0.850 (12.38M read / 14.57M prompt + write + read).
  - Claude: 31 calls with 34,522,611 read, 3,552,153 write and 540 uncached input tokens. That is a computed 90.7% read share, which no field reports.
  - fun-token-multi-chain's per-repo `cache_hit_rate` is `null` despite 2.14M Claude cache reads.
- **Per-run Claude read share (computed):**

  | Run | Repo / workflow | Read share | Cache writes |
  |---|---|---|---|
  | 48524802675 | coding-workflows implement | 96.8% | — |
  | 48497637525 | fun-token-multi-chain implement | 85.0% | — |
  | 48500513854 | coding-workflows review, PR 10989 | 76.2% | 627,946 |
  | 48518321491 | tele-funtoken review | 72.4% | 581,034 |

  The two review runs with high write volume are where prefix churn costs most.
- **Cache fragmentation (inference):** review runs write 0.58-0.63M cache tokens per 4 calls. The likely cause is per-round PR context that changes the prefix early. It cannot be confirmed without prompt-assembly logs; prefix-hash telemetry was rejected earlier (09-21-2), so no restructure is proposed.
- **Exact change:** add `compute_claude_cache_hit_rate` and an additive `claude_cache_hit_rate` field in `RUN_COST_TELEMETRY_FIELDS` and in the aggregates.

```python
def compute_claude_cache_hit_rate(values: dict[str, Any]) -> Optional[float]:
    read = _to_int(values.get("claude_cache_read_tokens"), 0)
    denom = _to_int(values.get("claude_input_tokens"), 0) + _to_int(values.get("claude_cache_write_tokens"), 0) + read
    return round(max(0.0, min(1.0, read / denom)), 6) if denom > 0 else None
```

- **Estimated impact:** cache tracking would cover 100% of Claude spend ($86.92), up from 0%. This lets future windows flag write-heavy runs such as 48518321491. It has no runtime effect.

Finding check: new — the prior "aggregate `cache_hit_rate`" verdicts (09-16, 09-20, 09-21-4) cover only OpenRouter `compute_cache_hit_rate`, and 11-28-2 C1 step 2 rejected synthetic resolver lines, not a Claude-specific field; the OpenRouter-only cause is present at `scripts/cost_audit.py:473`.

Memory retrieval effectiveness cannot be assessed; see AI Memory M1.

## Orchestrator Health

Indicators observed:

- **Repeated implement attempts:**
  - tele-funtoken issue 6334: run 48515312511 failed at `Commit changes`, then run 48535593978 failed at `Preflight destructive-commit guard` after $1.27 of Claude spend, with an `Unblock judge #6334` run (48530378353, 1,816 s) in between.
  - Issue 6304: run 48500664360 failed at the precheck, then run 48514642560 failed at `Run Codex implementation`.

  Trackable indicator: implement failures per issue. Two per issue in this window is the alert line.
- **Poller cancellations:** orchestrate_poll had 30 of 186 runs cancelled (16%), for example 48549126498 and 48512892229, which waited 1,482 s and were cancelled before their first step. The prior verdict treats these as normal concurrency-group replacement (09-21-2 Reliability 3).
- **Poller duration:** orchestrate_poll p50 405.5 s and p95 1,606 s. Runner wait was 0 s across 30 sampled runs, so poller duration is all compute. `ORCH_POLL_CYCLE_SUMMARY` (applied 10-08) is the indicator to watch.
- **Clarification and plan loops:** clarify had 10 successes in 131 runs and plan 13 in 116, with the rest skipped fan-out. Tele-funtoken issue 6343 progressed clarify (48546787778, 258 s) → plan (48547307235, 650 s) within the window. No clarification loop is visible.
- **Conflict-heal and resolver:** no `RESOLVER_TERMINAL` data reached the rows. This is a data gap.

There is no new orchestrator recommendation. The gate-abort reason (Reliability R1) is the change most relevant to stalled review progression.

## Pipeline Flow Bottlenecks

| Stage | p50 / p95 duration | Queue (runner wait p50 / p95) | Failures | Dominant overhead |
|---|---|---|---|---|
| clarify | 1 s / 301 s | n/a | 0 | skipped fan-out (121 of 131) |
| plan | 2 s / 750 s | n/a | 0 | skipped fan-out (103 of 116) |
| implement | 2 s / 1,492 s | 109 s / 1,143 s | 5 | queue; failed attempts ($2.73); Semble fallback in 5 of 5 runs |
| review_autofix | 985 s / 3,993 s | 478 s / 1,410 s | 11 | **queue (about half of p50, inferred)**; gate aborts with no reason (6) |
| ci | 438 s / 8,537 s | 227 s / 5,539 s | 1 | queue (long tail) |
| validate | 790 s / 792 s | n/a | 0 | 2 runs only |
| orchestrate_poll | 405.5 s / 1,606 s | 0 s / 0 s | 0 (30 cancelled) | compute |

**Separating the overheads:**
- **Queueing:** the largest end-to-end cost; review_autofix's median wait (478 s) is about half its median duration. The causes are account-wide (§26) and already tracked, so no new item.
- **Compute:** long review runs such as 48507112660 (6,876 s, $4.53) and 48527939090 (6,770 s, no telemetry) cannot be broken into steps without logs.
- **Retry:** `retries` is 0 on every listed run. Rework happens through new implement attempts, not reruns.
- **Merge and conflict:** no resolver telemetry this window.

**Fixes ordered by end-to-end impact:**
1. Reliability R1: gate abort reason.

   Finding check: new — no prior verdict; the cause is present at `scripts/review_autofix_step_evaluate_gate.sh:10,149`.
2. Reliability R2: implement Semble bootstrap reasons.

   Finding check: recurring — prior 2026-10-08 Reliability #4 already-implemented; 5 of 5 implement runs fell back this window.
3. Cost C1: Claude per-model cost attribution.

   Finding check: new — 11-28-2 C1 step 1 covered scalar fields only; evidence is run 48497637525.

## Per-Repo Breakdown

### shubhodeep1/tele-funtoken-msg-scoring
- **Bottlenecks:** review runs up to 3,759 s (48507882814) and 3,645 s (48507760224). Runner wait dominates the review family.
- **Failure modes:** 12 failures:
  - 4 at `Run reviewer models`: 48502713203 (5,340 s, no usage parsed), 48501403788, 48517931917, 48545363401.
  - 4 at `Evaluate review gate`.
  - 4 implement failures across issues 6334 and 6304.
- **Cost drivers:** $18.99 Claude over 16 calls; 8.56M OpenRouter tokens; cache hit rate 0.876. $3.30 spent on failed reviewer runs and $2.73 on failed implement runs.
- **Prioritized actions:**
  1. Reliability R1 (gate abort reason).

     Finding check: new — no prior verdict; runs 48500880803, 48520353029, 48530674391, 48531092301.
  2. Reliability R2 (implement Semble reasons).

     Finding check: recurring — prior 2026-10-08 Reliability #4 already-implemented; runs 48515312511 and 48535593978 each fell back.
  3. Prompt Cache P1 (Claude cache hit rate).

     Finding check: new — the OpenRouter-only cause is at `scripts/cost_audit.py:473`; review run 48518321491 has a computed Claude read share of 72.4%.

### shubhodeep1/fun-token-multi-chain
- **Bottlenecks:** implement run 48497637525 took 6,344 s.
- **Failure modes:** 2 gate failures (48522547225 and 48532296773, about 150 s each).
- **Cost drivers:** $51.87 Claude in a single run (48497637525). Per-repo `cache_hit_rate` is null.
- **Prioritized actions:**
  1. Cost C1 (per-model cost attribution).

     Finding check: new — no prior per-model verdict; run 48497637525.
  2. Reliability R1.

     Finding check: new — no prior verdict; runs 48522547225 and 48532296773.
  3. Prompt Cache P1.

     Finding check: new — the cause is at `scripts/cost_audit.py:473`; this repo's `cache_hit_rate` is null despite 2.14M Claude cache reads.

### shubhodeep1/coding-workflows
- **Bottlenecks:**
  - CI wall clock up to 10,905 s (48519677987), 8,798 s (48504573952) and 8,324 s (48511404633).
  - Review runs up to 6,876 s (48507112660).
  - CI runner-wait p95 is 5,539 s.
- **Failure modes:** 3 failures: CI shard 21 (48522526268), `Resolve trusted review support commit` (48516778930) and `Precheck approval phase label` (48499757708). All are one-offs, and each is dropped in the sections above.
- **Cost drivers:** $16.06 Claude over 12 calls; 6.07M OpenRouter tokens; cache hit rate 0.813.
- **Prioritized actions:**
  1. Reliability R2.

     Finding check: recurring — prior 2026-10-08 Reliability #4 already-implemented; run 48524802675 logged 2 runtime fallbacks and 0 queries.
  2. AI Memory M1.

     Finding check: recurring — 11-28-2 M1 applied; no `ai_memory` field on any coding-workflows row.
  3. Prompt Cache P1.

     Finding check: new — the cause is at `scripts/cost_audit.py:473`; review run 48500513854 has a computed Claude read share of 76.2%.

### shubhodeep1/binance-blessings
- 33 of 33 succeeded; p50 390 s, p95 1,391.4 s; no AI spend in the rows. No repo-specific action.

### shubhodeep1/bitsafe.io
- 32 of 32 succeeded; p50 268.5 s, p95 609.9 s. No repo-specific action.

### shubhodeep1/fbc_shutdown
- 32 of 32 succeeded; p50 182.5 s, p95 428.2 s. No repo-specific action.

### shubhodeep1/mongo-explorer
- 30 of 30 succeeded; p50 228.5 s, p95 915.1 s; no log telemetry. No repo-specific action.

### shubhodeep1/multi-user-ai-agent
- 31 of 31 succeeded; p50 233 s, p95 1,164 s; no log telemetry. No repo-specific action.

## Metrics Appendix

**Run outcomes**

| Repo | Runs | Success | Failure | Cancelled | Other | Failure rate | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| tele-funtoken-msg-scoring | 660 | 222 | 12 | 15 | 411 | 1.82% | 8 | 1,437.8 |
| coding-workflows | 601 | 202 | 3 | 20 | 376 | 0.50% | 7 | 2,614 |
| fun-token-multi-chain | 123 | 63 | 2 | 4 | 54 | 1.63% | 78 | 1,284.5 |
| binance-blessings | 33 | 33 | 0 | 0 | 0 | 0% | 390 | 1,391.4 |
| bitsafe.io | 32 | 32 | 0 | 0 | 0 | 0% | 268.5 | 609.9 |
| fbc_shutdown | 32 | 32 | 0 | 0 | 0 | 0% | 182.5 | 428.2 |
| multi-user-ai-agent | 31 | 31 | 0 | 0 | 0 | 0% | 233 | 1,164 |
| mongo-explorer | 30 | 30 | 0 | 0 | 0 | 0% | 228.5 | 915.1 |
| **Total** | **1,542** | **645** | **17** | **39** | **841** | **1.10%** | **9** | **1,694** |

**Failures by family and step**

| Family | Failures | Step (count) |
|---|---|---|
| review_autofix | 11 | Evaluate review gate (6), Run reviewer models (4), Resolve trusted review support commit (1) |
| implement | 5 | Precheck approval phase label (2), Commit changes (1), Preflight destructive-commit guard (1), Run Codex implementation (1) |
| ci | 1 | System-Python test shard (1) |

**Tokens, cost and cache**

| Metric | Value |
|---|---|
| Claude calls / cost | 31 / $86.92 (implement $60.53, review $26.40) |
| Claude input / output / cache write / cache read | 540 / 277,305 / 3,552,153 / 34,522,611 |
| Claude cache read share (computed, not a reported field) | 90.7% |
| OpenRouter calls / prompt / completion / total | 12 / 1,592,837 / 69,813 / 14,635,471 |
| OpenRouter cache write / read | 591,493 / 12,381,328 |
| `cache_hit_rate` (OpenRouter) | 0.850036 (coverage 1.0) |
| Codex tokens | 0 |
| `wall_clock_p50_ms` / `wall_clock_p99_ms` | 911,000 / 10,062,200 (41 samples) |
| `break_glass_count` / `context_budget_warn_count` | 0 / 0 |

**Runner wait by family**

| Family | p50 s | p95 s | Runs |
|---|---|---|---|
| review_autofix | 478 | 1,410 | 12 |
| ci | 227 | 5,539 | 3 |
| implement | 109 | 1,143 | 5 |
| orchestrate_poll | 0 | 0 | 30 |
| workflow_integrity | 0 | 0 | 1 |

**Semble and Serena**

| Metric | Value |
|---|---|
| Semble queries / bytes / sources | 8 / 315,749 (about 39.5 KB per query) / 47 |
| Semble bootstraps / failed / unused / total ms | 8 / 0 / 0 / 178,289 (about 22.3 s each) |
| Semble static_dup_bytes / echo lines dropped | 0 / 0 |
| Semble fallbacks (contract-test / runtime) | 25 (20 / 5); all 20 contract-test in CI, all 5 runtime in implement |
| Semble query success rate, review / implement | 8 of 8 / 0 of 5 |
| Serena queries / response bytes / tool calls / fallbacks | 0 / 0 / 0 / 0 |
| Per-target MCP availability (Serena) | probe_ok 0 / probe_failed 0 / probe_skipped 0 |
| Semble per-target breakdown | not available (`semble_targets` absent from the analysis context) |
| Other MCP servers observed | none |

**GH API:** no call-count, retry or rate-limit fields reached the analysis context. This is a data gap.

**Reviewer findings:** 4 runs carried finding lines; no findings were reported unavailable.

| Reviewer | Raised | Shared | Lone | Lone accepted / rejected |
|---|---|---|---|---|
| claude-sonnet-5.5 | 7 | 4 | 3 | 0 / 0 |
| glm-5.3-flash | 5 | 5 | 0 | 0 / 0 |
| claude-opus-5.5 | 1 | 1 | 0 | 0 / 0 |
| gpt-6-luna | 1 | 1 | 0 | 0 / 0 |

**Findings check**

| Status | Count |
|---|---|
| new | 3 (R1, C1, P1) |
| recurring | 2 (R2 / C2, M1) |
| reopened | 0 |
| unverified | 0 |
| dropped: already fixed on this ref | 2 (precheck ordering for 48499757708 / 48500664360; support-commit cause lines for 48516778930) |
| dropped: previously decided | 6 (runner queue-time fields; Semble index cache; reviewer straggler/quorum for 48502713203; phase-workflow fan-out gating; poller pre-step cancellation diagnostics; CI first-failing-test logging for 48522526268) |

**Data gaps**
- The run-logs directory `/home/runner/work/_temp/workflow-log-output` is absent, so no deep-dive excerpts were read and no quoted log lines appear in this report.
- Two failed runs were not selected for log download: 48499757708 and 48500664360.
- Only one success run was sampled (`success_sample_rate` 0.07).
- No `ai_memory`, GH API or resolver telemetry reached the run rows.
- `analysis/recommendation-processing-report.md` was readable; the findings check ran against it in full.

<!-- reviewer-findings-table v1 -->
## Reviewer Findings

Counts come from REVIEWER_FINDINGS lines in 4 of 168 review runs in the window; lines are read only from the capped sample of run logs this analysis downloaded, which favours failed and slow runs, so this is a sample, not every review run; 'lone' depends on the consolidator's merge of duplicate findings; runs reporting outcome=unavailable: 0.

Percentages (of lone findings) are shown only for reviewers with at least 20 lone findings in the window; below that, only the counts are shown.

| Reviewer | Runs | Findings raised | Lone | Lone rejected | Lone accepted |
|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` | 2 | 1 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.5` | 2 | 7 | 3 | 0 | 0 |
| `openai/gpt-6-luna` | 2 | 1 | 0 | 0 | 0 |
| `z-ai/glm-5.3-flash` | 4 | 5 | 0 | 0 | 0 |
